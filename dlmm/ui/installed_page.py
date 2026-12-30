# -*- coding: utf-8 -*-
"""Страница «Установленные»: включение/отключение и удаление модов."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkDiskCache, QNetworkRequest
from PyQt6.QtWidgets import (
    QApplication,
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QFrame,
    QGridLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from dlmm import __version__
from dlmm.config import app_data_dir
from dlmm.core import steam
from dlmm.core.collection import (
    CollectionItem,
    encode_collection,
    encode_collection_link,
    items_from_installed,
)
from dlmm.core.mods import InstalledMod, ModError, ModManager
from dlmm.api.gamebanana import ModRecord, canonical_profile_url
from dlmm.core.system import open_in_explorer, open_url
from dlmm.ui.theme import ACCENT, ACCENT_LIGHT, BORDER, CARD_HOVER, DIM, OK, TEXT
from dlmm.ui.widgets import FlowLayout, human_size
from dlmm.ui.workers import ApiWorker

# Категории GameBanana, которые меняют модель героя и чаще всего ломают
# камеру после обновлений игры (Violet и далее).
_CAMERA_CATEGORIES = {"Skins", "Model Replacement"}


class ModSwitch(QAbstractButton):
    """Клавиатурный переключатель: положение бегунка и подпись, не только цвет."""

    def __init__(self, mod: InstalledMod, parent=None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(mod.enabled)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        action = "Выключить" if mod.enabled else "Включить"
        self.setAccessibleName(f"{action} мод: {mod.mod_name or mod.file_name}")
        self.setAccessibleDescription("Нажмите пробел, чтобы переключить мод")
        self.setToolTip("Включить или отключить мод без удаления его файлов")
        self.setFixedSize(54, 30)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(3, 4, 48, 22)
        active = self.isChecked()
        painter.setBrush(QColor(OK if active else CARD_HOVER))
        painter.setPen(QPen(QColor(OK if active else BORDER), 1.0))
        painter.drawRoundedRect(track, 11, 11)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(TEXT if active else DIM))
        painter.drawEllipse(QRectF(30 if active else 6, 7, 16, 16))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(ACCENT_LIGHT), 1.5, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(QRectF(1, 1, 52, 28), 13, 13)
        painter.end()


class _Preview(QLabel):
    """Вписывает картинку в карточку, обрезая края, а не растягивая героев."""

    clicked = pyqtSignal()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._source = QPixmap()
        self.setObjectName("preview")
        self.setFixedSize(176, 99)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_source(self, pixmap: QPixmap) -> None:
        self._source = pixmap
        self._fit()

    def _fit(self) -> None:
        if self._source.isNull() or self.width() < 5:
            return
        size = QSize(self.width() - 2, self.height() - 2)
        pixmap = self._source.scaled(size, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                     Qt.TransformationMode.SmoothTransformation)
        self.setPixmap(pixmap.copy(max(0, (pixmap.width() - size.width()) // 2),
                                   max(0, (pixmap.height() - size.height()) // 2),
                                   size.width(), size.height()))

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._fit()


class InstalledCard(QFrame):
    """Плотная строка библиотеки: обложка, сведения и действия справа."""

    toggle_requested = pyqtSignal(object, bool)
    delete_requested = pyqtSignal(object)
    details_requested = pyqtSignal(object)

    def __init__(self, mod: InstalledMod, parent=None) -> None:
        super().__init__(parent)
        self.mod = mod
        self.setObjectName("installedCard")
        self.setProperty("active", mod.enabled)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._row_width = 0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 10, 11, 10)
        layout.setSpacing(12)

        self.preview = _Preview()
        layout.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignVCenter)

        details = QWidget()
        details.setObjectName("installedDetails")
        details.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        detail_layout = QVBoxLayout(details)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        detail_layout.setSpacing(5)
        self.name_label = QLabel(mod.mod_name or mod.file_name)
        self.name_label.setTextFormat(Qt.TextFormat.PlainText)
        self.name_label.setObjectName("installedName")
        self.name_label.setWordWrap(True)
        self.name_label.setFixedHeight(42)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        files = mod.file_names or [mod.file_name]
        detail = f"{mod.mod_name or mod.file_name}\nФайлы: {', '.join(files)}"
        if mod.category:
            detail += "\nКатегория: " + mod.category
        self.name_label.setToolTip(detail)
        self.preview.setToolTip(detail)
        detail_layout.addWidget(self.name_label)

        self.meta_label = QLabel(f"{mod.author or 'Автор неизвестен'} · {human_size(mod.size)}")
        self.meta_label.setTextFormat(Qt.TextFormat.PlainText)
        self.meta_label.setObjectName("dim")
        self.meta_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.meta_label.setToolTip(self.meta_label.text())
        detail_layout.addWidget(self.meta_label)
        self.category_label = QLabel(
            (mod.category or ("Звук" if mod.model.casefold() == "sound" else "Мод"))
            + (f" · файлов: {len(files)}" if len(files) > 1 else "")
        )
        self.category_label.setTextFormat(Qt.TextFormat.PlainText)
        self.category_label.setObjectName("installedCategory")
        self.category_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.category_label.setToolTip(self.category_label.text())
        detail_layout.addWidget(self.category_label)
        detail_layout.addStretch(1)
        layout.addWidget(details, 1)

        actions = QWidget()
        actions.setObjectName("installedActions")
        actions.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        action_layout = QVBoxLayout(actions)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(6)
        action_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        status = QHBoxLayout()
        status.setSpacing(4)
        self.state_label = QLabel("Включён" if mod.enabled else "Выключен")
        self.state_label.setObjectName("installedOn" if mod.enabled else "dim")
        if mod.enabled:
            # Статус включения виден независимо от акцентной палитры темы.
            self.state_label.setStyleSheet(f"QLabel {{ color: {OK}; font-weight: 600; }}")
        self.toggle = ModSwitch(mod)
        self.toggle.toggled.connect(self._request_toggle)
        status.addWidget(self.state_label)
        status.addWidget(self.toggle)
        action_layout.addLayout(status)

        self.delete_btn = QPushButton("Удалить")
        self.delete_btn.setObjectName("installedDelete")
        self.delete_btn.setAccessibleName(f"Удалить мод: {mod.mod_name or mod.file_name}")
        self.delete_btn.setToolTip("Удалить файлы этого мода; потребуется подтверждение")
        self.delete_btn.clicked.connect(lambda: self.delete_requested.emit(mod))
        action_layout.addWidget(self.delete_btn)
        if mod.mod_id is not None:
            record = ModRecord(mod.mod_id, mod.mod_name or mod.file_name, model=mod.model,
                               author=mod.author, category=mod.category,
                               preview_url=mod.preview_url, version=mod.source_version)
            if canonical_profile_url(record):
                self.preview.setCursor(Qt.CursorShape.PointingHandCursor)
                self.preview.clicked.connect(lambda: self.details_requested.emit(record))
        layout.addWidget(actions, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_row_width(self, width: int) -> None:
        """Обложка растёт вместе с колонкой, но оставляет место названию."""
        width = max(1, int(width))
        if self._row_width == width:
            return
        self._row_width = width
        cover_w = min(210, max(100, int(width * 0.32)))
        self.preview.setFixedSize(cover_w, max(66, round(cover_w * 9 / 16)))
        self.updateGeometry()

    def _request_toggle(self, enabled: bool) -> None:
        self.toggle.setEnabled(False)
        self.toggle_requested.emit(self.mod, enabled)


class InstalledPage(QWidget):
    """Список .vpk в game/citadel/addons с действиями."""

    details_requested = pyqtSignal(object)
    changed = pyqtSignal()  # моды включили/отключили/удалили
    repair_requested = pyqtSignal()  # общий безопасный ремонт из главного окна
    import_requested = pyqtSignal(str)  # вставить сборку (пустая строка = из буфера)

    def __init__(
        self,
        settings,
        mods: ModManager,
        client=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._mods = mods
        self._client = client

        # Кэш обложек: сначала показываем заглушку, затем подгружаем превью.
        self._icon_size = QSize(360, 202)
        self._icon_items: dict[str, _Preview] = {}
        self._cards: list[InstalledCard] = []
        self._pending_focus: str | None = None
        self._layout_cols = 0
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._layout_cards)
        self._pixmaps: dict[str, QPixmap] = {}
        self._placeholders: dict[str, QPixmap] = {}
        self._resolved: dict[str, str] = {}
        self._loading_urls: set[str] = set()
        self._profile_queue: list[InstalledMod] = []
        self._profile_pending: set[str] = set()
        self._profile_failed: set[str] = set()
        self._profile_workers: set[ApiWorker] = set()
        self._profile_active = 0

        self._nam = QNetworkAccessManager(self)
        cache = QNetworkDiskCache(self)
        cache_dir = app_data_dir() / "cache" / "previews"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.setCacheDirectory(str(cache_dir))
        cache.setMaximumCacheSize(128 * 1024 * 1024)
        self._nam.setCache(cache)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(9)

        head = QVBoxLayout()
        head.setSpacing(5)
        title = QLabel("Мои моды")
        title.setObjectName("sectionTitle")
        self._count_label = QLabel()
        self._count_label.setObjectName("installedSummary")
        head.addWidget(title)
        head.addWidget(self._count_label)
        root.addLayout(head)

        actions = FlowLayout(h_spacing=7, v_spacing=5)
        self._share_btn = QPushButton("Поделиться сборкой")
        self._share_btn.setObjectName("gold")
        self._share_btn.setToolTip("Скопировать список модов для импорта другим игроком")
        self._share_btn.clicked.connect(self._share_collection)
        self._import_btn = QPushButton("Импорт сборки")
        self._import_btn.setToolTip("Вставить сборку и скачать все моды по очереди")
        self._import_btn.clicked.connect(lambda: self.import_requested.emit(""))
        refresh_btn = QPushButton("Обновить")
        refresh_btn.clicked.connect(self.refresh)
        # Действия будут собраны ниже в одну переносимую панель.

        # Предупреждение: после обновления игры Steam заменяет gameinfo.gi,
        # и моды перестают загружаться. Показываем это прямо на странице.
        self._fix_bar = QWidget()
        fix_layout = QHBoxLayout(self._fix_bar)
        fix_layout.setContentsMargins(0, 0, 0, 0)
        self._fix_label = QLabel()
        self._fix_label.setObjectName("warn")
        self._fix_label.setWordWrap(True)
        fix_btn = QPushButton("Исправить")
        fix_btn.setObjectName("gold")
        fix_btn.clicked.connect(self.repair_requested.emit)
        fix_layout.addWidget(self._fix_label, 1)
        fix_layout.addWidget(fix_btn)
        self._fix_bar.setVisible(False)
        root.addWidget(self._fix_bar)

        # После обновления игры (Violet и новее) старые моды моделей/скинов
        # могут «приморозить» камеру. Это не ошибка установки, а несовместимость
        # самого мода — показываем подсказку и безопасный режим.
        self._camera_bar = QWidget()
        camera_layout = QHBoxLayout(self._camera_bar)
        camera_layout.setContentsMargins(0, 0, 0, 0)
        self._camera_label = QLabel(
            "Камера застревает? Для проверки отключите устаревшие модели и скины."
        )
        self._camera_label.setObjectName("warn")
        self._camera_label.setWordWrap(True)
        camera_layout.addWidget(self._camera_label, 1)
        self._camera_bar.setVisible(False)
        root.addWidget(self._camera_bar)

        toolbar = actions
        self._folder_btn = QPushButton("Папка модов")
        self._folder_btn.clicked.connect(self._open_folder)
        self._repair_btn = QPushButton("Починить моды")
        self._repair_btn.setObjectName("primary")
        self._repair_btn.setToolTip(
            "Проверить папку модов, способ загрузки и имена VPK, не удаляя моды"
        )
        self._repair_btn.clicked.connect(self.repair_requested.emit)
        self._camera_help_btn = QPushButton("Камера сломалась?")
        self._camera_help_btn.setToolTip("Отключить несовместимые моды и найти виновника")
        self._camera_help_btn.clicked.connect(self._show_camera_help)
        self._safe_btn = QPushButton("Отключить все")
        self._safe_btn.setObjectName("gold")
        self._safe_btn.setToolTip("Отключить моды для чистой проверки игры, не удаляя файлы")
        self._safe_btn.clicked.connect(self._toggle_all)
        toolbar.addWidget(self._repair_btn)
        toolbar.addWidget(self._safe_btn)
        toolbar.addWidget(self._camera_help_btn)
        toolbar.addWidget(self._folder_btn)
        toolbar.addWidget(self._share_btn)
        toolbar.addWidget(self._import_btn)
        toolbar.addWidget(refresh_btn)

        filters = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText("Поиск по моим модам…")
        self._search.setToolTip("Ищет по названию, автору, категории и имени VPK")
        self._search.setClearButtonEnabled(True)
        self._search.setAccessibleName("Поиск по установленным модам")
        self._search.textChanged.connect(self._layout_cards)
        self._status_filter = QComboBox()
        self._status_filter.addItems(["Все моды", "Активные", "Выключенные"])
        self._status_filter.setAccessibleName("Фильтр по состоянию мода")
        self._status_filter.currentIndexChanged.connect(self._layout_cards)
        filters.addWidget(self._search, 1)
        filters.addWidget(self._status_filter)
        self._shown_label = QLabel()
        self._shown_label.setObjectName("dim")
        self._shown_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        filters.addWidget(self._shown_label)
        root.addLayout(filters)
        root.addLayout(toolbar)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.viewport().installEventFilter(self)
        self._card_host = QWidget()
        self._grid = QGridLayout(self._card_host)
        self._grid.setContentsMargins(0, 0, 2, 2)
        self._grid.setSpacing(8)
        self._grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._scroll.setWidget(self._card_host)
        self._library_stack = QStackedWidget()
        self._library_stack.addWidget(self._scroll)
        self._empty_panel = QFrame()
        self._empty_panel.setObjectName("panel")
        empty_layout = QVBoxLayout(self._empty_panel)
        empty_layout.setContentsMargins(24, 24, 24, 24)
        empty_layout.setSpacing(10)
        empty_layout.addStretch(1)
        self._empty_label = QLabel()
        self._empty_label.setObjectName("installedEmpty")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._empty_label.setStyleSheet(f"QLabel {{ color: {DIM}; background: transparent; border: 0; font-size: 15px; }}")
        empty_layout.addWidget(self._empty_label)
        self._reset_filters = QPushButton("Сбросить фильтр")
        self._reset_filters.setObjectName("gold")
        self._reset_filters.clicked.connect(self._clear_filters)
        empty_layout.addWidget(self._reset_filters, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_layout.addStretch(1)
        self._library_stack.addWidget(self._empty_panel)
        root.addWidget(self._library_stack, 1)

        self._hint_label = QLabel()
        self._hint_label.setObjectName("dim")
        self._hint_label.setWordWrap(True)
        root.addWidget(self._hint_label)

    # ------------------------------------------------------------ данные
    def refresh(self) -> None:
        mods = self._mods.list_installed()
        # Сохранить позицию прокрутки и клавиатурный фокус при переключении.
        scroll = self._scroll.verticalScrollBar().value()
        focus = QApplication.focusWidget()
        focus_key = self._pending_focus or next((card.mod.file_name for card in self._cards
                                                if focus is card.toggle), None)
        self._pending_focus = None
        while self._grid.count():
            self._grid.takeAt(0)
        for card in self._cards:
            card.hide()
            card.deleteLater()
        self._cards.clear()
        self._icon_items.clear()
        for mod in mods:
            card = InstalledCard(mod, self._card_host)
            card.toggle_requested.connect(self._schedule_toggle)
            card.delete_requested.connect(self._delete_mod)
            card.details_requested.connect(self.details_requested.emit)
            self._cards.append(card)
            self._icon_items[mod.file_name] = card.preview
            self._apply_row_icon(mod, card.preview)
        count_enabled = sum(mod.enabled for mod in mods)
        self._count_label.setText(
            f"Всего: {len(mods)}   ·   Включено: {count_enabled}   ·   Выключено: {len(mods)-count_enabled}"
        )
        self._layout_cards()
        self._scroll.verticalScrollBar().setValue(scroll)
        if focus_key is not None:
            for card in self._cards:
                if card.mod.file_name == focus_key and not card.isHidden():
                    card.toggle.setFocus()
                    break

        any_enabled = any(mod.enabled for mod in mods)
        self._safe_btn.setText("Отключить все" if any_enabled else "Включить все")
        self._safe_btn.setEnabled(bool(mods))
        self._safe_btn.setToolTip("Отключить все моды, сохранив файлы" if any_enabled
                                  else "Включить все установленные моды")
        camera_risk = any(
            mod.enabled and mod.model.casefold() == "mod"
            and mod.category in _CAMERA_CATEGORIES
            for mod in mods
        )
        self._camera_bar.setVisible(camera_risk)
        needs_fix = bool(mods) and self._mods.mods_search_path_enabled() is False
        self._fix_bar.setVisible(needs_fix)
        if needs_fix:
            self._fix_label.setText(
                "Игра не видит папку addons: в gameinfo.gi пропала строка "
                "Game citadel/addons (так бывает после обновления Deadlock)."
            )
        vanilla = getattr(self._mods, "is_vanilla_active", lambda: False)()
        if vanilla:
            self._hint_label.setText("Моды временно убраны для чистого запуска. Верните их через кнопку в боковом меню.")
            self._empty_label.setText("Ваши моды сохранены.\nСейчас выбран запуск без модов.")
        elif not self._settings.game_path:
            self._hint_label.setText(
                "Путь к игре не задан. Откройте «Настройки» и нажмите "
                "«Найти автоматически» или укажите папку игры вручную."
            )
        elif not steam.is_game_dir(self._settings.game_path):
            self._hint_label.setText(
                "Путь к игре не похож на Deadlock (нет game/citadel). "
                "Проверьте папку на странице «Настройки»."
            )
        elif self._mods.has_noncanonical_slots():
            self._hint_label.setText(
                "Есть моды с именами, которые игра игнорирует. Она читает "
                "только pak01_dir.vpk … pak99_dir.vpk — нажмите "
                "«Починить моды»."
            )
        elif not mods:
            self._hint_label.setText(
                "Моды не установлены. Откройте «Каталог модов» и нажмите "
                "«Установить» на любой карточке."
            )
        else:
            self._hint_label.setText(
                "Выключенные моды не загружаются игрой; файлы остаются на диске."
            )
        self._share_btn.setEnabled(bool(mods))

    def eventFilter(self, obj, event):  # noqa: N802 (Qt API)
        if hasattr(self, "_scroll") and obj is self._scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._layout_timer.start(0)
        return super().eventFilter(obj, event)

    def _layout_cards(self, *_args) -> None:
        if not hasattr(self, "_grid"):
            return
        query = self._search.text().strip().casefold()
        mode = self._status_filter.currentIndex()
        shown = []
        while self._grid.count():
            self._grid.takeAt(0)
        width = self._scroll.viewport().width() - 2
        # Горизонтальные карточки читаемы от ~470 px; широкое окно
        # использует две/три колонки без мелких обложек и названий.
        gap = self._grid.horizontalSpacing()
        cols = max(1, min(3, (max(0, width) + gap) // 500))
        for card in self._cards:
            mod = card.mod
            haystack = " ".join([mod.mod_name, mod.file_name, mod.author, mod.category,
                                  *(mod.file_names or [])]).casefold()
            visible = ((not query or all(word in haystack for word in query.split()))
                       and (mode == 0 or mod.enabled == (mode == 1)))
            card.setVisible(visible)
            if visible:
                shown.append(card)
        for col in range(max(self._layout_cols, cols)):
            self._grid.setColumnStretch(col, 1 if col < cols else 0)
            self._grid.setColumnMinimumWidth(col, 0)
        self._layout_cols = cols
        card_width = max(1, (width - gap * (cols - 1)) // cols)
        for i, card in enumerate(shown):
            card.set_row_width(card_width)
            self._grid.addWidget(card, i // cols, i % cols)
        self._shown_label.setText(f"{len(shown)} / {len(self._cards)}")
        empty_text = ("Ничего не найдено.\nПопробуйте другой запрос или сбросьте фильтр." if self._cards
                      else "Ваша коллекция пока пуста.\nУстановите любой мод в каталоге, чтобы управлять им здесь.")
        if not self._cards and getattr(self._mods, "is_vanilla_active", lambda: False)():
            empty_text = "Ваши моды сохранены.\nСейчас выбран запуск без модов."
        self._empty_label.setText(empty_text)
        self._reset_filters.setVisible(bool(self._cards) and not shown)
        self._library_stack.setCurrentWidget(self._scroll if shown else self._empty_panel)

    def _clear_filters(self) -> None:
        self._search.clear()
        self._status_filter.setCurrentIndex(0)
        self._layout_cards()

    def _schedule_toggle(self, mod: InstalledMod, enabled: bool) -> None:
        # Не уничтожать сигналивший виджет внутри обработки нажатия.
        self._pending_focus = mod.file_name
        QTimer.singleShot(0, lambda: self._apply_row_enabled(mod, enabled))

    def _apply_row_enabled(self, mod: InstalledMod, enabled: bool) -> None:
        try:
            for name in mod.file_names or [mod.file_name]:
                self._mods.set_enabled(name, enabled)
        except ModError as exc:
            QMessageBox.warning(self, "Не удалось переключить мод", str(exc))
        self.refresh()
        self.changed.emit()

    def _toggle_all(self) -> None:
        """Безопасный режим: выключить все моды или вернуть их обратно."""
        mods = self._mods.list_installed()
        if not mods:
            return
        self._set_all_enabled(not any(mod.enabled for mod in mods))

    def _set_all_enabled(self, enabled: bool) -> None:
        mods = self._mods.list_installed()
        if not mods:
            return
        errors: list[str] = []
        for mod in mods:
            try:
                for name in mod.file_names or [mod.file_name]:
                    self._mods.set_enabled(name, enabled)
            except ModError as exc:
                errors.append(str(exc))
        self.refresh()
        self.changed.emit()
        if errors:
            QMessageBox.warning(
                self,
                "Не удалось переключить все моды",
                "\n".join(errors[:6]),
            )
        else:
            self._hint_label.setText(
                "Все моды включены."
                if enabled
                else "Все моды отключены. Запустите игру и проверьте камеру."
            )

    def _share_collection(self) -> None:
        all_mods = self._mods.list_installed()
        if not all_mods:
            QMessageBox.information(
                self,
                "Поделиться сборкой",
                "Сначала установите хотя бы один мод — тогда сборкой можно "
                "поделиться.",
            )
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("Поделиться сборкой")
        dialog.setSizeGripEnabled(True)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        title = QLabel("Сборка установленных модов")
        title.setObjectName("h2")
        layout.addWidget(title)

        hint = QLabel(
            "Сборка — это список модов, а не сами файлы. Отправьте текст или "
            "ссылку другу: он вставит её в «Импорт сборки», и менеджер "
            "скачает моды с GameBanana по очереди."
        )
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        include_disabled = QCheckBox("Включать отключённые моды")
        layout.addWidget(include_disabled)

        editor = QPlainTextEdit()
        editor.setReadOnly(True)
        editor.setMinimumHeight(170)
        layout.addWidget(editor, 1)

        status = QLabel()
        status.setObjectName("dim")
        status.setWordWrap(True)
        layout.addWidget(status)

        row = QHBoxLayout()
        row.addStretch(1)
        copy_btn = QPushButton("Копировать текст")
        copy_btn.setObjectName("primary")
        link_btn = QPushButton("Копировать ссылку")
        link_btn.setObjectName("gold")
        save_btn = QPushButton("Сохранить .txt")
        close_btn = QPushButton("Закрыть")
        row.addWidget(copy_btn)
        row.addWidget(link_btn)
        row.addWidget(save_btn)
        row.addWidget(close_btn)
        layout.addLayout(row)

        state: dict[str, list[CollectionItem]] = {"items": []}

        def refresh() -> None:
            chosen = [
                mod
                for mod in all_mods
                if include_disabled.isChecked() or mod.enabled
            ]
            items = items_from_installed(chosen)
            state["items"] = items
            editor.setPlainText(
                encode_collection(items)
                if items
                else "# В сборке нет модов — включите хотя бы один."
            )
            text = f"Модов в сборке: {len(items)}"
            if not include_disabled.isChecked():
                hidden = sum(
                    1
                    for mod in all_mods
                    if not mod.enabled and mod.mod_id is not None
                )
                if hidden:
                    text += f" · отключённых пропущено: {hidden}"
            manual = sum(1 for mod in all_mods if mod.mod_id is None)
            if manual:
                text += f" · без ссылки GameBanana (не переносятся): {manual}"
            text += (
                " · текст работает всегда, ссылка — при включённой "
                "ассоциации протокола."
            )
            status.setText(text)
            for button in (copy_btn, link_btn, save_btn):
                button.setEnabled(bool(items))

        def copy_text() -> None:
            QApplication.clipboard().setText(editor.toPlainText())
            status.setText(
                "Текст сборки скопирован. Отправьте его другу одним сообщением."
            )

        def copy_link() -> None:
            link = encode_collection_link(state["items"])
            QApplication.clipboard().setText(link)
            status.setText(
                "Ссылка скопирована. Друг откроет её — менеджер покажет "
                "импорт сборки."
            )

        def save_file() -> None:
            path, _filter = QFileDialog.getSaveFileName(
                dialog,
                "Сохранить сборку",
                "deadlock-сборка.txt",
                "Текстовый файл (*.txt);;Все файлы (*)",
            )
            if not path:
                return
            try:
                Path(path).write_text(editor.toPlainText(), encoding="utf-8")
            except OSError as exc:
                QMessageBox.warning(dialog, "Не удалось сохранить", str(exc))
                return
            status.setText(f"Сборка сохранена: {path}")

        include_disabled.toggled.connect(refresh)
        copy_btn.clicked.connect(copy_text)
        link_btn.clicked.connect(copy_link)
        save_btn.clicked.connect(save_file)
        close_btn.clicked.connect(dialog.accept)
        refresh()

        dialog.resize(720, 540)
        dialog.setMinimumSize(520, 420)
        dialog.exec()

    def _show_camera_help(self) -> None:
        """Подсказка по «сломанной камере» после обновлений Deadlock."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Камера сломалась — что делать")
        dialog.setMinimumWidth(560)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        title = QLabel("Камера застряла в герое или не двигается?")
        title.setObjectName("h2")
        title.setWordWrap(True)
        layout.addWidget(title)

        text = QLabel(
            "После обновления Deadlock (Violet и новее) старые моды моделей и "
            "скинов ломают камеру: в VMDL-файле изменились точки крепления и "
            "камеры. Сам менеджер это не исправляет — виноват устаревший файл "
            "мода.\n\n"
            "Что делать:\n"
            "1. Нажмите «Отключить все» вверху страницы и запустите игру. "
            "Если камера работает — виноват один из модов.\n"
            "2. Включайте моды по одному переключателями на карточках "
            "(сначала звук и HUD, потом скины/модели) и находите виновника.\n"
            "3. Обновите этот мод на GameBanana: автор мог выпустить фикс. "
            "Обычно достаточно скачать мод заново.\n"
            "4. Если фикса нет — используйте Camera Fixer или Attachment "
            "Fixer: они правят точки камеры внутри VPK."
        )
        text.setWordWrap(True)
        text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(text)

        row = QHBoxLayout()
        disable_btn = QPushButton("Отключить все моды")
        disable_btn.setObjectName("gold")
        disable_btn.clicked.connect(lambda: self._set_all_enabled(False))
        disable_btn.clicked.connect(dialog.accept)
        row.addWidget(disable_btn)
        camera_btn = QPushButton("Открыть Camera Fixer")
        camera_btn.clicked.connect(
            lambda: open_url("https://gamebanana.com/tools/24567")
        )
        row.addWidget(camera_btn)
        attach_btn = QPushButton("Attachment Fixer")
        attach_btn.clicked.connect(
            lambda: open_url("https://gamebanana.com/tools/24554")
        )
        row.addWidget(attach_btn)
        row.addStretch(1)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(dialog.reject)
        row.addWidget(close_btn)
        layout.addLayout(row)
        dialog.exec()

    # ------------------------------------------------------------ обложки
    def _apply_row_icon(self, mod: InstalledMod, item: _Preview) -> None:
        key = mod.file_name
        url = mod.preview_url or self._resolved.get(key, "")
        if url:
            self._resolved[key] = url
            pixmap = self._pixmaps.get(url)
            if pixmap is not None:
                item.set_source(pixmap)
                return
            item.set_source(self._placeholder_icon(mod))
            self._load_icon(url, key)
            return

        item.set_source(self._placeholder_icon(mod))
        if mod.mod_id is not None and self._client is not None:
            self._queue_profile(mod)

    def _placeholder_icon(self, mod: InstalledMod) -> QPixmap:
        """Заглушка с первой буквой названия, пока не загрузилась обложка."""
        text = (mod.mod_name or mod.file_name or "?").strip()
        letter = text[:1].upper() if text else "?"
        cached = self._placeholders.get(letter)
        if cached is not None:
            return cached

        width, height = self._icon_size.width(), self._icon_size.height()
        pixmap = QPixmap(width, height)
        pixmap.fill(QColor(0, 0, 0, 0))
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#1b2420"))
        painter.setPen(QColor("#3a4740"))
        painter.drawRoundedRect(0, 0, width - 1, height - 1, 7, 7)
        painter.setPen(QColor("#c8a96a"))
        font = painter.font()
        font.setBold(True)
        font.setPointSize(36)
        painter.setFont(font)
        painter.drawText(
            pixmap.rect(), Qt.AlignmentFlag.AlignCenter, letter
        )
        painter.end()
        self._placeholders[letter] = pixmap
        return pixmap

    def _load_icon(self, url: str, key: str) -> None:
        if url in self._pixmaps or url in self._loading_urls:
            return
        self._loading_urls.add(url)
        request = QNetworkRequest(QUrl(url))
        request.setHeader(
            QNetworkRequest.KnownHeaders.UserAgentHeader,
            f"DeadlockModManager/{__version__}",
        )
        reply = self._nam.get(request)
        reply.finished.connect(lambda r=reply, u=url: self._icon_done(r, u))

    def _icon_done(self, reply, url: str) -> None:
        self._loading_urls.discard(url)
        try:
            data = bytes(reply.readAll())
        finally:
            reply.deleteLater()
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            return
        scaled = pixmap.scaled(
            self._icon_size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        target = self._icon_size
        if scaled.width() > target.width() or scaled.height() > target.height():
            x = max(0, (scaled.width() - target.width()) // 2)
            y = max(0, (scaled.height() - target.height()) // 2)
            scaled = scaled.copy(x, y, target.width(), target.height())
        self._pixmaps[url] = scaled
        for name, item in self._icon_items.items():
            if self._resolved.get(name) == url:
                item.set_source(scaled)

    # --------------------------------------------------- профиль (mod_id)
    def _queue_profile(self, mod: InstalledMod) -> None:
        key = mod.file_name
        if (
            key in self._profile_pending
            or key in self._profile_failed
            or key in self._resolved
        ):
            return
        self._profile_pending.add(key)
        self._profile_queue.append(mod)
        self._pump_profiles()

    def _pump_profiles(self) -> None:
        client = self._client
        if client is None:
            return
        while self._profile_active < 3 and self._profile_queue:
            mod = self._profile_queue.pop(0)
            fn = (
                client.get_sound_profile
                if mod.model.casefold() == "sound"
                else client.get_mod_profile
            )
            worker = ApiWorker(fn, mod.mod_id, parent=self)
            self._profile_workers.add(worker)
            self._profile_active += 1
            worker.ok.connect(lambda profile, m=mod: self._on_profile(m, profile))
            worker.err.connect(lambda _message, m=mod: self._on_profile_failed(m))
            worker.finished.connect(
                lambda w=worker, m=mod: self._on_profile_finished(w, m)
            )
            worker.start()

    def _on_profile(self, mod: InstalledMod, profile) -> None:
        url = ""
        if isinstance(profile, dict):
            url = str(profile.get("preview_url") or "")
        key = mod.file_name
        if not url:
            self._profile_failed.add(key)
            return
        self._resolved[key] = url
        # Сохраняем обложку в installed.json: при следующем запуске не
        # придётся заново запрашивать профиль.
        try:
            self._mods.set_preview_url(key, url)
        except OSError:
            pass
        item = self._icon_items.get(key)
        if item is not None:
            pixmap = self._pixmaps.get(url)
            if pixmap is not None:
                item.set_source(pixmap)
            else:
                self._load_icon(url, key)

    def _on_profile_failed(self, mod: InstalledMod) -> None:
        self._profile_failed.add(mod.file_name)

    def _on_profile_finished(self, worker: ApiWorker, mod: InstalledMod) -> None:
        self._profile_active = max(0, self._profile_active - 1)
        self._profile_workers.discard(worker)
        worker.deleteLater()
        self._profile_pending.discard(mod.file_name)
        self._pump_profiles()

    def shutdown(self) -> None:
        self._profile_queue.clear()
        workers = list(self._profile_workers)
        for worker in workers:
            if worker.isRunning():
                worker.wait(1500)
                if worker.isRunning():
                    worker.terminate()
                    worker.wait(500)
        self._profile_workers.clear()
        self._profile_active = 0

    # ------------------------------------------------------------ действия
    def _delete_mod(self, mod: InstalledMod) -> None:
        files = mod.file_names or [mod.file_name]
        extra = f"\nФайлов в моде: {len(files)}." if len(files) > 1 else ""
        answer = QMessageBox.question(
            self,
            "Удаление мода",
            f"Удалить «{mod.mod_name or mod.file_name}» из папки модов?{extra}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            for name in files:
                self._mods.delete(name)
        except ModError as exc:
            QMessageBox.warning(self, "Не удалось удалить", str(exc))
        self.refresh()
        self.changed.emit()

    def _open_folder(self) -> None:
        addons = self._mods.addons_dir
        if addons is not None and addons.parent.exists():
            open_in_explorer(addons if addons.exists() else addons.parent)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        self.refresh()
