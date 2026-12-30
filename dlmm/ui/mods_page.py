# -*- coding: utf-8 -*-
"""Страница каталога модов: лента GameBanana, поиск, установка."""
from __future__ import annotations

import logging
import time
from pathlib import Path

from PyQt6.QtCore import QEvent, QRect, QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkDiskCache,
    QNetworkReply,
    QNetworkRequest,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QListView,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QProgressBar,
    QScrollArea,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from dlmm import __version__
from dlmm.api.gamebanana import (
    CatalogCategory,
    ModFile,
    ModRecord,
    parse_mmdl_model,
    parse_mmdl_url,
    record_from_dict,
    record_to_dict,
    safe_filename,
)
from dlmm.api.hero_categories import read_hero_cache, save_hero_cache
from dlmm.config import MOD_CATEGORIES, MOD_SORTS, app_data_dir
from dlmm.core import steam
from dlmm.core.collection import CollectionItem, parse_collection
from dlmm.core.mods import ModError
from dlmm.ui.widgets import (
    FlowLayout,
    ModCard,
    human_count,
    human_size,
)
from dlmm.ui.workers import ApiWorker, CatalogLoader, DownloadWorker, SearchLoader

_SKINS_ID = next(
    (cat_id for _label, name, cat_id in MOD_CATEGORIES if name == "Skins"), 0
)
# Виртуальная категория «Аудио»: звуки лежат в отдельном разделе GameBanana
# (Sound/Index), а не среди модов, и не должны смешиваться с каталогом.
_AUDIO_ID = -1
logger = logging.getLogger("dlmm")


def _plural(count: int, one: str, few: str, many: str) -> str:
    """44 -> «героя», 12 -> «героев», 21 -> «герой»."""
    tail = count % 100
    if 11 <= tail <= 14:
        return many
    tail = count % 10
    if tail == 1:
        return one
    if 2 <= tail <= 4:
        return few
    return many


_ZWSP = "\u200b"  # невидимый пробел: даёт Qt точку переноса строки


def _soft_wrap(text: str, step: int = 24) -> str:
    """Расставляет невидимые точки переноса в очень длинных именах.

    Имена файлов на GameBanana часто идут одним «словом» из десятков
    символов. Без точек переноса Qt не умеет разрывать такое слово, и оно
    обрезается. Сами символы невидимы, а всплывающая подсказка показывает
    исходное имя без них.
    """
    out: list[str] = []
    run = 0
    for ch in text:
        out.append(ch)
        run += 1
        if ch in "_-/." or run >= step:
            out.append(_ZWSP)
            run = 0
    return "".join(out)


class _WrappingItemDelegate(QStyledItemDelegate):
    """Строка списка переносит длинный текст и растёт по высоте."""

    def __init__(self, view: QListWidget) -> None:
        super().__init__(view)
        self._view = view

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 (Qt API)
        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        width = max(120, self._view.viewport().width() - 12)
        metrics = option.fontMetrics
        rect = metrics.boundingRect(
            QRect(0, 0, width, 10000),
            int(Qt.TextFlag.TextWordWrap),
            text,
        )
        return QSize(width, max(24, rect.height() + 8))


class ModsPage(QWidget):
    """Каталог модов Deadlock с GameBanana (Game ID 20948)."""

    details_requested = pyqtSignal(object)
    installed_changed = pyqtSignal()
    queue_changed = pyqtSignal(int)

    def __init__(self, settings, client, mods, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._client = client
        self._mods = mods

        self._cards: list[ModCard] = []
        # Текущая раскладка: сколько колонок и какие карточки видимы. Нужна,
        # чтобы не перестраивать всю сетку на каждый пиксель изменения размера.
        self._layout_cols = 0
        self._layout_card_w = 0
        self._layout_visible: list[ModCard] = []
        self._page = 0            # последняя загруженная страница каталога
        self._total = 0
        self._loader: CatalogLoader | None = None
        self._search_worker: SearchLoader | None = None
        self._search_mode = False
        self._search_query = ""
        self._search_page = 0
        self._pending_search: str | None = None
        self._pending_refresh = False
        self._no_more = False
        self._catalog_busy = False
        self._catalog_started = False
        self._catalog_error = ""
        self._downloads: dict[int, dict] = {}
        self._download_seq = 0
        self._favorites_only = False
        self._fav_cards: dict[tuple[str, int], ModCard] = {}
        self._notify_seq = 0
        self._active_download: int | None = None
        self._closing = False
        self._detail_workers: set[ApiWorker] = set()
        self._update_translation_workers: dict[int, ApiWorker] = {}
        self._batch_success = False
        self._batch_failed = False
        self._card_failures: dict[tuple[str, int], str] = {}
        self._card_cancelled: set[tuple[str, int]] = set()
        self._audio_mode = False
        self._downloads_panel = None
        # Очередь импортированной сборки: моды скачиваются по одному,
        # чтобы не забивать канал и общую панель загрузок.
        self._collection_queue: list[CollectionItem] = []
        self._collection_running = False
        self._collection_total = 0
        self._collection_done = 0
        self._collection_ok = 0
        self._collection_skipped = 0
        self._collection_failed: list[str] = []

        # --- фильтры каталога (как на deadlockru.ru)
        self._sort = MOD_SORTS[0][1]
        self._category_id: int | None = None
        self._hero_id: int | None = None
        self._heroes: list[CatalogCategory] | None = None
        self._hero_panel_open = False
        self._hero_source = ""
        self._hero_state = "idle"
        self._hero_cache_path = app_data_dir() / "hero_categories.json"
        self._categories_worker: ApiWorker | None = None
        self._heroes_worker: ApiWorker | None = None
        self._category_buttons: dict[int, QPushButton] = {}
        self._category_labels: dict[int, str] = {
            cat_id: label for label, _name, cat_id in MOD_CATEGORIES
        }
        self._sort_buttons: dict[str, QPushButton] = {}
        self._hero_buttons: dict[int, QPushButton] = {}
        self._hero_scroll: QScrollArea | None = None
        self._hero_flow: FlowLayout | None = None
        self._hero_toggle: QPushButton | None = None

        self._nam = QNetworkAccessManager(self)
        cache = QNetworkDiskCache(self)
        cache.setCacheDirectory(str(app_data_dir() / "cache"))
        cache.setMaximumCacheSize(256 * 1024 * 1024)
        self._nam.setCache(cache)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 10)
        root.setSpacing(7)

        # --- шапка
        head = QHBoxLayout()
        titles = QVBoxLayout()
        title = QLabel("Каталог модов")
        title.setObjectName("h2")
        titles.addWidget(title)
        titles.addStretch(1)
        head.addLayout(titles)
        head.addStretch(1)
        self._import_btn = QPushButton("Импорт сборки")
        self._import_btn.setObjectName("gold")
        self._import_btn.setToolTip(
            "Вставьте сборку, присланную другим игроком: менеджер скачает "
            "и установит все моды по очереди."
        )
        self._import_btn.clicked.connect(lambda: self.open_import_dialog())
        head.addWidget(self._import_btn)
        self._refresh_btn = QPushButton("Обновить")
        self._refresh_btn.clicked.connect(self.refresh)
        head.addWidget(self._refresh_btn)
        root.addLayout(head)

        # --- поиск
        search_row = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText(
            "Поиск по каталогу: ввод — фильтр загруженных, Enter — поиск на GameBanana"
        )
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._on_search_changed)
        self._search.returnPressed.connect(self._start_search)
        search_row.addWidget(self._search, 1)
        self._search_btn = QPushButton("Найти")
        self._search_btn.setToolTip("Искать по всему каталогу GameBanana (Enter)")
        self._search_btn.clicked.connect(self._start_search)
        search_row.addWidget(self._search_btn)
        root.addLayout(search_row)

        # --- панель фильтров: сортировка, категории, герои
        filters = QFrame()
        filters.setObjectName("filterPanel")
        fl = QVBoxLayout(filters)
        fl.setContentsMargins(10, 7, 10, 8)
        fl.setSpacing(5)

        # Нативные раскладки Qt для верхних фильтров. Сортировка помещается
        # в одну строку, а каталог категорий прокручивается по горизонтали.
        sort_row = QHBoxLayout()
        sort_row.setSpacing(6)
        for label, alias in MOD_SORTS:
            btn = QPushButton(label)
            btn.setObjectName("tab")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, a=alias: self._set_sort(a))
            self._sort_buttons[alias] = btn
            sort_row.addWidget(btn)
        self._fav_btn = QPushButton("★ Избранное")
        self._fav_btn.setObjectName("chip")
        self._fav_btn.setCheckable(True)
        self._fav_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._fav_btn.setToolTip(
            "Показать только моды, отмеченные звёздочкой на карточке"
        )
        self._fav_btn.clicked.connect(self._toggle_favorites)
        sort_row.addWidget(self._fav_btn)
        self._reset_btn = QPushButton("Сбросить фильтры")
        self._reset_btn.setObjectName("gold")
        self._reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reset_btn.clicked.connect(self._reset_filters)
        self._reset_btn.hide()
        sort_row.addWidget(self._reset_btn)
        sort_row.addStretch(1)
        fl.addLayout(sort_row)

        category_row = QHBoxLayout()
        category_row.setSpacing(6)
        self._category_scroll = QScrollArea(filters)
        self._category_scroll.setWidgetResizable(True)
        self._category_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._category_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._category_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._category_holder = QWidget()
        category_flow = QHBoxLayout(self._category_holder)
        category_flow.setContentsMargins(0, 0, 0, 0)
        category_flow.setSpacing(5)
        for label, _name, cat_id in MOD_CATEGORIES:
            btn = QPushButton(label)
            btn.setObjectName("chip")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=cat_id: self._set_category(c))
            self._category_buttons[cat_id] = btn
            category_flow.addWidget(btn)
        self._audio_btn = QPushButton("♪ Аудио")
        self._audio_btn.setObjectName("chip")
        self._audio_btn.setCheckable(True)
        self._audio_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._audio_btn.setToolTip(
            "Звуки из отдельного раздела GameBanana: VO, удары, музыка"
        )
        self._audio_btn.clicked.connect(lambda: self._set_category(_AUDIO_ID))
        self._category_buttons[_AUDIO_ID] = self._audio_btn
        category_flow.addWidget(self._audio_btn)
        category_flow.addStretch(1)
        self._category_scroll.setWidget(self._category_holder)
        self._category_scroll.setFixedHeight(45)
        self._category_scroll.setToolTip("Прокрутите список вправо, чтобы увидеть все категории")
        category_row.addWidget(self._category_scroll, 1)

        self._hero_toggle = QPushButton("Выбрать героя  ▾")
        self._hero_toggle.setObjectName("heroToggle")
        self._hero_toggle.setCheckable(True)
        self._hero_toggle.setToolTip("Открыть список героев и отфильтровать моды по персонажу")
        self._hero_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hero_toggle.clicked.connect(self._toggle_heroes)
        category_row.addWidget(self._hero_toggle, 0, Qt.AlignmentFlag.AlignTop)
        fl.addLayout(category_row)

        self._hero_panel = QWidget()
        hero_panel_layout = QVBoxLayout(self._hero_panel)
        hero_panel_layout.setContentsMargins(0, 0, 0, 0)
        hero_panel_layout.setSpacing(6)
        hero_status_row = QHBoxLayout()
        self._hero_status = QLabel()
        self._hero_status.setWordWrap(True)
        self._hero_status.setObjectName("dim")
        hero_status_row.addWidget(self._hero_status, 1)
        self._hero_retry = QPushButton("Обновить список")
        self._hero_retry.setObjectName("gold")
        self._hero_retry.clicked.connect(self._load_heroes)
        hero_status_row.addWidget(self._hero_retry)
        hero_panel_layout.addLayout(hero_status_row)

        self._hero_scroll = QScrollArea()
        self._hero_scroll.setObjectName("heroScroll")
        self._hero_scroll.setWidgetResizable(True)
        self._hero_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._hero_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._hero_scroll.setFixedHeight(158)
        self._hero_holder = QWidget()
        self._hero_flow = FlowLayout(self._hero_holder, h_spacing=5, v_spacing=4)
        self._hero_scroll.setWidget(self._hero_holder)
        hero_panel_layout.addWidget(self._hero_scroll)
        self._hero_panel.hide()
        fl.addWidget(self._hero_panel)

        root.addWidget(filters)

        # Состояние запроса видно сразу, даже когда в сетке ещё нет карточек.
        self._catalog_state = QFrame()
        self._catalog_state.setObjectName("filterPanel")
        state_layout = QVBoxLayout(self._catalog_state)
        state_layout.setContentsMargins(12, 8, 12, 8)
        state_layout.setSpacing(5)
        self._catalog_state_title = QLabel("Загружаем каталог модов…")
        self._catalog_state_title.setObjectName("h2")
        self._catalog_state_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._catalog_state_title.setWordWrap(True)
        state_layout.addWidget(self._catalog_state_title)
        self._catalog_state_detail = QLabel("Получаем список модов с GameBanana. Это может занять несколько секунд.")
        self._catalog_state_detail.setObjectName("dim")
        self._catalog_state_detail.setTextFormat(Qt.TextFormat.PlainText)
        self._catalog_state_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._catalog_state_detail.setWordWrap(True)
        state_layout.addWidget(self._catalog_state_detail)
        self._catalog_progress = QProgressBar()
        self._catalog_progress.setRange(0, 0)  # без выдуманного процента
        self._catalog_progress.setTextVisible(False)
        self._catalog_progress.setMaximumWidth(360)
        self._catalog_progress.setFixedHeight(8)
        state_layout.addWidget(self._catalog_progress, 0, Qt.AlignmentFlag.AlignHCenter)
        self._catalog_retry = QPushButton("Повторить загрузку")
        self._catalog_retry.clicked.connect(self._retry_catalog)
        state_layout.addWidget(self._catalog_retry, 0, Qt.AlignmentFlag.AlignHCenter)
        self._catalog_retry.hide()
        root.addWidget(self._catalog_state)

        # --- сетка карточек
        self._grid_holder = QWidget()
        self._grid = QGridLayout(self._grid_holder)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(8)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        # Горизонтальная прокрутка не нужна: карточки всегда подгоняются
        # под ширину вьюпорта.
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._scroll.setWidget(self._grid_holder)

        self._relayout_timer = QTimer(self)
        self._relayout_timer.setSingleShot(True)
        self._relayout_timer.setInterval(60)
        self._relayout_timer.timeout.connect(self._relayout)

        # Ширина вьюпорта меняется после изменения размера окна; ловим это
        # событие и пересчитываем колонки с небольшой задержкой, а не на
        # каждый кадр перетаскивания рамки.
        self._scroll.viewport().installEventFilter(self)
        self._hero_scroll.viewport().installEventFilter(self)
        # Бесконечная лента: догружаем следующую страницу, когда прокрутка
        # подходит к концу (или контент ещё не заполнил вьюпорт).
        bar = self._scroll.verticalScrollBar()
        bar.valueChanged.connect(self._on_scroll_value)
        bar.rangeChanged.connect(self._on_scroll_range)
        root.addWidget(self._scroll, 1)

        # --- низ: счётчик + «загрузить ещё»
        bottom = QHBoxLayout()
        self._count_label = QLabel("Загрузка каталога…")
        self._count_label.setObjectName("dim")
        bottom.addWidget(self._count_label)
        self._notify_label = QLabel()
        self._notify_label.setObjectName("dim")
        self._notify_label.setWordWrap(True)
        bottom.addWidget(self._notify_label, 1)
        bottom.addStretch(1)
        self._more_btn = QPushButton("Загрузить ещё")
        self._more_btn.clicked.connect(self._fetch)
        bottom.addWidget(self._more_btn)
        root.addLayout(bottom)

        self._error_label = QLabel()
        self._error_label.setObjectName("warn")
        self._error_label.setWordWrap(True)
        self._error_label.hide()
        root.addWidget(self._error_label)

        self._sync_filter_buttons()

        # первая загрузка — чуть позже показа окна, чтобы UI отрисовался
        self._initial_catalog_timer = QTimer(self)
        self._initial_catalog_timer.setSingleShot(True)
        self._initial_catalog_timer.timeout.connect(self._initial_catalog_load)
        self._initial_catalog_timer.start(150)
        self._categories_timer = QTimer(self)
        self._categories_timer.setSingleShot(True)
        self._categories_timer.timeout.connect(self._load_categories)
        self._categories_timer.start(450)

    @staticmethod
    def _retire_worker(worker: QThread) -> None:
        # Qt emits finished just before native thread teardown is complete.
        # Synchronize before scheduling destruction, especially on Windows.
        worker.wait()
        worker.deleteLater()

    # ------------------------------------------------------------- каталог
    def _initial_catalog_load(self) -> None:
        if not self._catalog_started and not self._closing:
            self.refresh()

    def refresh(self) -> None:
        """Сбрасывает каталог и грузит первую страницу с текущими фильтрами."""
        if self._closing:
            return
        if self._loader is not None or self._search_worker is not None:
            self._pending_refresh = True
            return
        # Повтор через «Обновить» сохраняет активный поиск и выбранные фильтры.
        if self._search_mode and self._search_query:
            self._run_search(self._search_query)
            return
        self._pending_search = None
        self._pending_refresh = False
        self._search_mode = False
        self._search_query = ""
        self._search_page = 0
        self._no_more = False
        self._catalog_error = ""
        self._clear_cards()
        self._page = 0
        self._total = 0
        self._scroll.verticalScrollBar().setValue(0)
        self._relayout()
        self._fetch()

    # ------------------------------------------------------------- фильтры
    def _clear_search_mode(self) -> None:
        """Выход из глобального поиска и «Избранного» при выборе фильтра."""
        if self._favorites_only:
            self._favorites_only = False
            self._fav_btn.setChecked(False)
            self._clear_favorite_cards()
        if not self._search_mode and not self._search.text():
            return
        self._search.blockSignals(True)
        self._search.clear()
        self._search.blockSignals(False)
        self._search_mode = False
        self._search_query = ""
        self._search_page = 0

    def _set_sort(self, alias: str) -> None:
        self._clear_search_mode()
        self._sort = alias or MOD_SORTS[0][1]
        self._sync_filter_buttons()
        self.refresh()

    def _set_category(self, cat_id: int) -> None:
        self._clear_search_mode()
        cat_id = int(cat_id)
        if cat_id == _AUDIO_ID:
            self._audio_mode = True
            self._category_id = None
            self._hero_id = None
        else:
            self._audio_mode = False
            self._category_id = cat_id or None
            # Герои — это подкатегории «Скинов», с другой категорией несовместимы.
            if self._category_id != _SKINS_ID:
                self._hero_id = None
        self._sync_filter_buttons()
        self.refresh()

    def _set_hero(self, hero_id: int) -> None:
        self._clear_search_mode()
        self._audio_mode = False
        self._hero_id = int(hero_id) or None
        if self._hero_id:
            self._category_id = _SKINS_ID
        self._sync_filter_buttons()
        self.refresh()

    def _reset_filters(self) -> None:
        self._clear_search_mode()
        self._favorites_only = False
        self._fav_btn.setChecked(False)
        self._clear_favorite_cards()
        self._sort = MOD_SORTS[0][1]
        self._audio_mode = False
        self._category_id = None
        self._hero_id = None
        self._sync_filter_buttons()
        self.refresh()

    def _active_filter_label(self) -> str:
        if not (
            self._category_id
            or self._hero_id
            or self._audio_mode
            or self._sort != MOD_SORTS[0][1]
        ):
            return ""
        parts: list[str] = []
        if self._audio_mode:
            parts.append("Аудио")
        if self._category_id:
            parts.append(self._category_labels.get(self._category_id, ""))
        if self._hero_id:
            hero = self._hero_name()
            if hero:
                parts.append(hero)
        parts.append(
            next(
                (label for label, alias in MOD_SORTS if alias == self._sort),
                "",
            )
        )
        return " · ".join(part for part in parts if part)

    def _hero_name(self) -> str:
        if self._heroes and self._hero_id:
            for hero in self._heroes:
                if hero.cat_id == self._hero_id:
                    return hero.name
        return ""

    def _sync_filter_buttons(self) -> None:
        for alias, btn in self._sort_buttons.items():
            btn.setChecked(alias == self._sort)
        for cat_id, btn in self._category_buttons.items():
            if cat_id == _AUDIO_ID:
                selected = self._audio_mode
            else:
                selected = (
                    (not self._audio_mode and self._category_id is None)
                    if cat_id == 0
                    else cat_id == self._category_id and not self._audio_mode
                )
            btn.setChecked(selected)
        for hero_id, btn in self._hero_buttons.items():
            selected = self._hero_id is None if hero_id == 0 else hero_id == self._hero_id
            btn.setChecked(selected)
        if self._hero_toggle is not None:
            # Звуки не делятся по героям — в режиме «Аудио» список прячем.
            self._hero_toggle.setVisible(not self._audio_mode)
            arrow = "▴" if self._hero_panel_open else "▾"
            count = len(self._heroes or [])
            suffix = (
                f"  ·  {count} {_plural(count, 'герой', 'героя', 'героев')}"
                if count
                else ""
            )
            chosen = f"  ·  {self._hero_name().replace('&', '&&')}" if self._hero_id else ""
            label = "Скрыть список героев" if self._hero_panel_open else "Выбрать героя"
            self._hero_toggle.setText(f"{label}  {arrow}{suffix}{chosen}")
            self._hero_toggle.setChecked(self._hero_panel_open)
        if self._hero_scroll is not None:
            self._hero_panel.setVisible(self._hero_panel_open and not self._audio_mode)
        active = bool(
            self._category_id
            or self._hero_id
            or self._audio_mode
            or self._favorites_only
            or self._sort != MOD_SORTS[0][1]
        )
        self._reset_btn.setVisible(active)
        count = len(self._settings.favorites)
        self._fav_btn.setText(
            f"★ Избранное  {count}" if count else "★ Избранное"
        )
        self._fav_btn.setChecked(self._favorites_only)
        if self._audio_mode:
            self._search.setPlaceholderText(
                "Поиск по звукам: ввод — фильтр загруженных, Enter — поиск"
            )
        else:
            self._search.setPlaceholderText(
                "Поиск по каталогу: ввод — фильтр загруженных, Enter — поиск на GameBanana"
            )

    def _load_categories(self) -> None:
        if self._closing or self._categories_worker is not None:
            return
        worker = ApiWorker(self._client.get_categories, parent=self)
        self._categories_worker = worker
        worker.ok.connect(self._on_categories)
        worker.err.connect(lambda _msg: None)  # счётчики — необязательный бонус
        worker.finished.connect(self._on_categories_finished, Qt.ConnectionType.QueuedConnection)
        worker.start()

    def _on_categories(self, categories: list) -> None:
        if self._closing:
            return
        counts = {
            category.cat_id: category.count
            for category in categories
            if isinstance(category, CatalogCategory)
        }
        for cat_id, btn in self._category_buttons.items():
            label = self._category_labels.get(cat_id, "")
            if label and counts.get(cat_id):
                btn.setText(f"{label}  {human_count(counts[cat_id])}")

    def _on_categories_finished(self) -> None:
        if self._categories_worker is not None:
            self._retire_worker(self._categories_worker)
            self._categories_worker = None

    def _toggle_heroes(self) -> None:
        self._hero_panel_open = not self._hero_panel_open
        if self._hero_panel_open and (self._heroes is None or self._hero_state == "error"):
            self._load_heroes()
        self._sync_filter_buttons()
        if self._hero_panel_open:
            self._resize_hero_holder()

    def _load_heroes(self) -> None:
        if self._heroes_worker is not None or not _SKINS_ID or self._closing:
            return
        if self._heroes is None:
            # Ни при медленном интернете, ни при недоступности GameBanana
            # пользователь не видит пустую панель: категории уже доступны.
            self._heroes, self._hero_source = read_hero_cache(self._hero_cache_path)
            self._populate_heroes()
        self._hero_state = "loading"
        self._hero_status.setText(f"Обновляем список GameBanana… Пока — {self._hero_source}.")
        self._hero_status.setToolTip("")
        self._hero_retry.setEnabled(False)
        self._hero_retry.setText("Загрузка…")
        worker = ApiWorker(self._client.get_subcategories, _SKINS_ID, parent=self)
        self._heroes_worker = worker
        worker.ok.connect(self._on_heroes)
        worker.err.connect(self._on_heroes_error)
        worker.finished.connect(self._on_heroes_finished, Qt.ConnectionType.QueuedConnection)
        worker.start()

    def _on_heroes(self, heroes: list) -> None:
        if self._closing:
            return
        valid = {h.cat_id: h for h in (heroes if isinstance(heroes, (list, tuple)) else ())
                 if isinstance(h, CatalogCategory) and h.cat_id > 0 and h.name.strip()}
        if not valid:
            self._on_heroes_error("GameBanana вернул пустой или неполный ответ.")
            return
        self._heroes = list(valid.values())
        self._hero_state = "ready"
        self._hero_source = "последний полученный список"
        save_hero_cache(self._hero_cache_path, self._heroes)
        self._hero_status.setText("Список обновлён с GameBanana.")
        self._hero_status.setToolTip("")
        self._populate_heroes()

    def _on_heroes_error(self, message: str) -> None:
        if self._closing:
            return
        if self._heroes is None:
            self._heroes, self._hero_source = read_hero_cache(self._hero_cache_path)
            self._populate_heroes()
        self._hero_state = "error"
        self._hero_status.setText(
            f"GameBanana недоступна. Показан {self._hero_source}; "
            "сами моды по-прежнему требуют соединения."
        )
        self._hero_status.setToolTip(message)
        logger.warning("Не удалось обновить категории героев: %s", message)

    def _on_heroes_finished(self) -> None:
        if self._heroes_worker is not None:
            self._retire_worker(self._heroes_worker)
            self._heroes_worker = None
        self._hero_retry.setText("Повторить" if self._hero_state == "error" else "Обновить список")
        self._hero_retry.setEnabled(not self._closing)

    def _populate_heroes(self) -> None:
        flow = self._hero_flow
        if flow is None:
            return
        while flow.count():
            item = flow.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._hero_buttons.clear()

        self._add_hero_chip(flow, "Все герои", 0)
        # API отдаёт героев в порядке популярности/подкатегорий, а не по
        # алфавиту: сортируем по имени, чтобы список было легко листать.
        heroes = sorted(
            self._heroes or [],
            key=lambda hero: (hero.name.casefold(), hero.cat_id),
        )
        for hero in heroes:
            name = hero.name.replace("&", "&&")  # Qt не съедает знак в Mo & Krill
            text = f"{name}  {human_count(hero.count)}" if hero.count else name
            self._add_hero_chip(flow, text, hero.cat_id)
        flow.invalidate()
        self._resize_hero_holder()
        self._sync_filter_buttons()

    def _resize_hero_holder(self) -> None:
        if self._hero_flow is None or self._hero_scroll is None:
            return
        width = self._hero_scroll.viewport().width()
        if width <= 0:
            return
        # QScrollArea с пользовательским FlowLayout на некоторых стилях
        # Qt не учитывает heightForWidth. Явная минимальная высота даёт
        # прокрутить все строки, а не только первые попавшие в viewport.
        height = self._hero_flow.heightForWidth(width)
        self._hero_holder.setMinimumHeight(height)
        self._hero_flow.activate()
        self._hero_holder.updateGeometry()

    def _add_hero_chip(self, flow: FlowLayout, text: str, hero_id: int) -> None:
        btn = QPushButton(text)
        btn.setObjectName("chip")
        btn.setCheckable(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _=False, h=hero_id: self._set_hero(h))
        btn.setEnabled(
            not ((self._loader is not None and self._loader.isRunning())
                 or (self._search_worker is not None and self._search_worker.isRunning()))
        )
        flow.addWidget(btn)
        self._hero_buttons[hero_id] = btn

    # -------------------------------------------------------------- поиск
    def _start_search(self) -> None:
        """Ищет по всему каталогу GameBanana (кнопка «Найти» / Enter)."""
        if self._closing:
            return
        query = self._search.text().strip()
        if len(query) < 2:
            self._error_label.setText("Введите хотя бы 2 символа для поиска.")
            self._error_label.show()
            return
        if self._favorites_only:
            # Глобальный поиск ищет по всему каталогу, а не только по избранному.
            self._favorites_only = False
            self._fav_btn.setChecked(False)
            self._clear_favorite_cards()
            self._sync_filter_buttons()
        # Если каталог ещё грузится, запоминаем запрос и выполним его сразу
        # после завершения текущего запроса — иначе Enter «терялся».
        if (
            (self._loader is not None and self._loader.isRunning())
            or (self._search_worker is not None and self._search_worker.isRunning())
        ):
            self._pending_search = query
            self._count_label.setText(f"Поиск «{query}» начнётся после загрузки…")
            return
        self._run_search(query)

    def _run_search(self, query: str) -> None:
        self._pending_search = None
        self._pending_refresh = False
        self._error_label.hide()
        self._search_mode = True
        self._search_query = query
        self._search_page = 0
        self._no_more = False
        self._catalog_error = ""
        self._total = 0
        self._clear_cards()
        self._scroll.verticalScrollBar().setValue(0)
        self._relayout()
        self._fetch()

    def _run_pending_search(self) -> None:
        if self._closing:
            return
        query = self._pending_search
        if query is None:
            return
        self._pending_search = None
        if query == self._search.text().strip():
            self._run_search(query)

    def _retry_catalog(self) -> None:
        # Не сбрасываем фильтры, поиск или уже загруженные страницы.
        if self._closing or self._loader is not None or self._search_worker is not None:
            return
        self._catalog_error = ""
        self._fetch()

    def _fetch(self) -> None:
        if self._closing or self._exhausted() or self._loader is not None or self._search_worker is not None:
            return
        if self._search_mode:
            self._fetch_search()
            return
        self._catalog_started = True
        self._catalog_error = ""
        self._set_busy(True)
        self._error_label.hide()
        self._loader = CatalogLoader(
            self._client,
            self._page + 1,
            self._settings.per_page,
            sort=self._sort,
            category_id=self._hero_id or self._category_id,
            kind="sound" if self._audio_mode else "mod",
            parent=self,
        )
        self._loader.got.connect(self._on_loaded)
        self._loader.err.connect(self._on_error)
        self._loader.finished.connect(self._on_loader_finished, Qt.ConnectionType.QueuedConnection)
        self._loader.start()

    def _fetch_search(self) -> None:
        if self._closing or self._search_worker is not None or self._loader is not None or self._exhausted():
            return
        self._catalog_started = True
        self._catalog_error = ""
        self._set_busy(True)
        self._error_label.hide()
        self._search_worker = SearchLoader(
            self._client,
            self._search_query,
            self._search_page + 1,
            self._settings.per_page,
            kind="sound" if self._audio_mode else "mod",
            parent=self,
        )
        self._search_worker.got.connect(self._on_search_loaded)
        self._search_worker.err.connect(self._on_error)
        self._search_worker.finished.connect(self._on_search_finished, Qt.ConnectionType.QueuedConnection)
        self._search_worker.start()

    def _on_search_finished(self) -> None:
        if self._search_worker is not None:
            self._retire_worker(self._search_worker)
            self._search_worker = None
        if self._pending_refresh:
            self._pending_refresh = False
            QTimer.singleShot(0, self.refresh)
            return
        QTimer.singleShot(0, self._run_pending_search)
        if not self._catalog_error:
            QTimer.singleShot(0, self._autoload_if_needed)

    def _on_search_loaded(self, records: list, total: int) -> None:
        if self._closing:
            return
        self._search_page += 1
        self._total = total
        if not records:
            self._no_more = True
        previous = len(self._cards)
        self._append_records(records)
        if len(self._cards) == previous:
            self._no_more = True
        self._update_counts()
        self._set_busy(False)

    def _on_loader_finished(self) -> None:
        if self._loader is not None:
            self._retire_worker(self._loader)
            self._loader = None
        if self._pending_refresh:
            self._pending_refresh = False
            QTimer.singleShot(0, self.refresh)
            return
        QTimer.singleShot(0, self._run_pending_search)
        if not self._catalog_error:
            QTimer.singleShot(0, self._autoload_if_needed)

    def _set_busy(self, busy: bool) -> None:
        self._catalog_busy = busy
        self._refresh_btn.setEnabled(not busy)
        self._more_btn.setEnabled(not busy and not self._exhausted())
        self._search_btn.setEnabled(not busy)
        self._reset_btn.setEnabled(not busy)
        if self._hero_toggle is not None:
            self._hero_toggle.setEnabled(not busy)
        for button in (
            list(self._category_buttons.values())
            + list(self._sort_buttons.values())
            + list(self._hero_buttons.values())
        ):
            button.setEnabled(not busy)
        self._more_btn.setText("Загрузка…" if busy else "Загрузить ещё")
        self._update_catalog_state()

    def _update_catalog_state(self) -> None:
        if self._favorites_only:
            busy = False
            error = ""
        else:
            busy = self._catalog_busy or (not self._catalog_started and not self._cards)
            error = self._catalog_error
        visible = self._visible_cards()
        self._catalog_progress.setVisible(busy)
        self._catalog_retry.setVisible(bool(error) and not busy)
        if busy:
            self._catalog_state_title.setText("Ищем моды…" if self._search_mode else
                "Загружаем ещё моды…" if self._cards else "Загружаем каталог модов…")
            self._catalog_state_detail.setText("Получаем данные с GameBanana. Это может занять несколько секунд.")
        elif error:
            self._catalog_state_title.setText("Не удалось загрузить моды")
            self._catalog_state_detail.setText(f"{error}\nПроверьте соединение и повторите. Выбранные фильтры сохранятся.")
        elif not visible:
            self._catalog_state_title.setText("Ничего не найдено")
            if self._favorites_only:
                detail = "В избранном пока нет подходящих модов. Добавляйте их звёздочкой в каталоге."
            elif self._search.text().strip() and not self._search_mode:
                detail = "Среди загруженных модов совпадений нет. Нажмите Enter для поиска по всему GameBanana."
            else:
                detail = "По этим критериям модов нет. Попробуйте другой запрос или измените фильтры."
            self._catalog_state_detail.setText(detail)
        self._catalog_state.setVisible(bool(busy or error or not visible))

    def _exhausted(self) -> bool:
        """Все доступные записи уже загружены — «Загрузить ещё» не нужен."""
        if self._no_more:
            return True
        return self._total > 0 and len(self._cards) >= self._total

    def _append_records(self, records: list) -> None:
        installed_ids = {
            (str(getattr(mod, "model", "Mod")).casefold(), mod.mod_id)
            for mod in self._mods.list_installed() if mod.mod_id is not None
        }
        favorite_ids = self._favorite_keys()
        known_ids = {self._record_key(card.record) for card in self._cards}
        live_favorites = {self._record_key(record): record_to_dict(record)
                          for record in records if self._record_key(record) in favorite_ids}
        changed = False
        for index, item in enumerate(self._settings.favorites):
            cached = record_from_dict(item)
            if cached is not None and self._record_key(cached) in live_favorites:
                live = live_favorites[self._record_key(cached)]
                if live != item:
                    self._settings.favorites[index] = live
                    changed = True
        if changed:
            self._settings.save()
        for record in records:
            # При пагинации каталог может «сдвинуться» и отдать уже загруженный мод.
            if self._record_key(record) in known_ids:
                continue
            known_ids.add(self._record_key(record))
            card = ModCard(
                record,
                installed=self._record_key(record) in installed_ids,
                parent=self._grid_holder,
            )
            card.set_favorite(self._record_key(record) in favorite_ids)
            card.install_requested.connect(self._on_install_clicked)
            card.details_requested.connect(self._show_mod_details)
            card.favorite_toggled.connect(self._on_favorite_toggled)
            self._cards.append(card)
            if record.preview_url:
                self._load_preview(card)
        self._relayout()
        self._sync_download_cards()
        self._update_catalog_state()

    def _on_loaded(self, records: list, next_page: int, total: int) -> None:
        if self._closing:
            return
        self._page = next_page - 1
        self._total = total
        previous = len(self._cards)
        self._append_records(records)
        if len(self._cards) == previous:
            self._no_more = True
        self._update_counts()
        self._set_busy(False)

    def _on_error(self, message: str) -> None:
        if self._closing:
            return
        self._catalog_error = self._friendly_error(message)
        self._set_busy(False)
        self._error_label.hide()
        self._count_label.setText("Не удалось загрузить моды — нажмите «Повторить загрузку»")

    def _update_counts(self) -> None:
        self._update_catalog_state()
        visible = self._visible_cards()
        if self._favorites_only:
            query = self._search.text().strip()
            text = f"Избранное: {len(visible)}"
            if query:
                text += f" · найдено по «{query}»"
            self._count_label.setText(text)
            return
        if self._search_mode:
            if self._search.text().strip() and self._search.text().strip() != self._search_query:
                self._count_label.setText(
                    f"Поиск «{self._search_query}»: показано {len(visible)} "
                    f"из {len(self._cards)}"
                )
            else:
                self._count_label.setText(
                    f"Поиск «{self._search_query}»: {len(self._cards)} "
                    f"из ~{self._total} совпадений"
                )
        elif self._search.text().strip():
            self._count_label.setText(
                f"Найдено {len(visible)} из загруженных {len(self._cards)}"
            )
        else:
            active = self._active_filter_label()
            suffix = f" · {active}" if active else ""
            if (
                not self._category_id
                and not self._hero_id
                and not self._audio_mode
                and self._total
            ):
                self._category_buttons[0].setText(
                    f"{self._category_labels[0]}  {human_count(self._total)}"
                )
            self._count_label.setText(
                f"Показано {len(self._cards)} из ~{self._total}{suffix}"
            )

    def _on_search_changed(self) -> None:
        if not self._search.text().strip() and self._search_mode:
            self._search_mode = False
            self._search_query = ""
            self._search_page = 0
            self.refresh()
            return
        if not self._search.text().strip() and self._favorites_only:
            self._relayout()
            self._update_counts()
            return
        self._relayout()
        self._update_counts()

    # ------------------------------------------------------------ избранное
    def _favorite_keys(self) -> set[tuple[str, int]]:
        result = set()
        for item in self._settings.favorites:
            record = record_from_dict(item) if isinstance(item, dict) else None
            if record is not None:
                result.add(self._record_key(record))
        return result

    def _favorite_ids(self) -> set[int]:
        return {mod_id for _, mod_id in self._favorite_keys()}

    def is_favorite(self, record: ModRecord) -> bool:
        return self._record_key(record) in self._favorite_keys()

    def _toggle_favorites(self) -> None:
        self._favorites_only = bool(self._fav_btn.isChecked())
        if not self._favorites_only:
            self._clear_favorite_cards()
        self._sync_filter_buttons()
        self._relayout()
        self._update_counts()

    def _show_mod_details(self, record: ModRecord) -> None:
        if not self._closing:
            self.details_requested.emit(record)

    def load_mod_details(self, page) -> None:
        if self._closing:
            return
        record = page.record
        self.cancel_update_translation(page)
        page.loading()
        worker = ApiWorker(self._client.get_details_profile, record.model, record.mod_id, parent=self)
        self._detail_workers.add(worker)
        worker.ok.connect(page.set_profile)
        worker.err.connect(page.set_error)
        worker.finished.connect(lambda w=worker: self._detail_finished(w), Qt.ConnectionType.QueuedConnection)
        worker.start()

    def cancel_update_translation(self, page) -> None:
        previous = self._update_translation_workers.pop(id(page), None)
        if previous is not None:
            previous.requestInterruption()

    def load_update_translation(self, page, profile) -> None:
        """Only translate short, public changelog notes. Render details first."""
        if self._closing:
            return
        self.cancel_update_translation(page)
        from copy import deepcopy
        from PyQt6 import sip
        from dlmm.api.translation import translate_public_text, TranslationError
        import time
        key = id(page)
        # Do not pass names, files, account/settings, or author prose to translation.
        copy = deepcopy({k: profile[k] for k in ("updates", "updates_count", "updates_error") if k in profile})

        def run():
            deadline = time.monotonic() + 30
            def canceled():
                return worker.isInterruptionRequested() or time.monotonic() > deadline
            for update in copy.get("updates", [])[:3]:
                targets = [(update, "title", "title_original")]
                targets.extend((c, "text", "original") for c in update.get("changes", [])[:12])
                for target, key_text, orig in targets:
                    if canceled():
                        return copy
                    if not target.get("needs_ru"):
                        continue
                    original = str(target.get(orig) or target.get(key_text) or "")
                    if not original.strip() or len(original.encode("utf-8")) > 1500:
                        continue
                    try:
                        translated = translate_public_text(original, should_cancel=canceled)
                    except TranslationError:
                        return copy
                    if translated and translated != original:
                        target[key_text] = translated
                        target["needs_ru"] = False
            return copy

        worker = ApiWorker(run, parent=self)
        self._detail_workers.add(worker)
        self._update_translation_workers[key] = worker

        def deliver(result):
            if self._update_translation_workers.get(key) is worker and not sip.isdeleted(page):
                page.set_translated_updates(result)

        def finished():
            if self._update_translation_workers.get(key) is worker:
                self._update_translation_workers.pop(key, None)
            self._detail_finished(worker)

        worker.ok.connect(deliver, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(finished, Qt.ConnectionType.QueuedConnection)
        worker.start()

    def detail_install_state(self, record: ModRecord) -> tuple[bool, bool]:
        key = self._record_key(record)
        installed = key in {(str(getattr(m, "model", "Mod")).casefold(), m.mod_id)
                            for m in self._mods.list_installed()}
        queued = any(self._record_key(e["ctx"][0]) == key for e in self._downloads.values())
        return installed, queued

    def _detail_finished(self, worker: ApiWorker) -> None:
        self._retire_worker(worker)
        self._detail_workers.discard(worker)

    def _on_favorite_toggled(self, record: ModRecord, favorite: bool) -> None:
        items = [
            dict(item)
            for item in self._settings.favorites
            if isinstance(item, dict)
            and (str(item.get("model") or "Mod").casefold(), str(item.get("mod_id"))) != (record.model.casefold(), str(record.mod_id))
        ]
        if favorite:
            items.append(record_to_dict(record))
        self._settings.favorites = items
        self._settings.save()

        for card in list(self._cards) + list(self._fav_cards.values()):
            if self._record_key(card.record) == self._record_key(record):
                card.set_favorite(favorite)
        if not favorite:
            card = self._fav_cards.pop(self._record_key(record), None)
            if card is not None and all(card is not c for c in self._cards):
                card.hide()
                card.deleteLater()

        self._sync_filter_buttons()
        if self._favorites_only:
            self._relayout()
        self._update_counts()

    def _favorite_cards(self) -> list[ModCard]:
        """Карточки избранных модов — в том числе вне загруженных страниц."""
        installed_ids = {
            (str(getattr(mod, "model", "Mod")).casefold(), mod.mod_id)
            for mod in self._mods.list_installed() if mod.mod_id is not None
        }
        loaded = {self._record_key(card.record): card for card in self._cards}
        wanted: list[ModCard] = []
        for item in self._settings.favorites:
            record = record_from_dict(item) if isinstance(item, dict) else None
            if record is None:
                continue
            key = self._record_key(record)
            card = loaded.get(key) or self._fav_cards.get(key)
            if card is None:
                card = ModCard(
                    record,
                    installed=self._record_key(record) in installed_ids,
                    parent=self._grid_holder,
                )
                card.install_requested.connect(self._on_install_clicked)
                card.details_requested.connect(self._show_mod_details)
                card.favorite_toggled.connect(self._on_favorite_toggled)
                if record.preview_url:
                    self._load_preview(card)
                self._fav_cards[key] = card
            elif self._fav_cards.get(key) not in (None, card):
                # Мод загрузился в каталоге — снимок из избранного больше не
                # нужен, освобождаем его, чтобы не копить скрытые виджеты.
                stale = self._fav_cards[key]
                if all(stale is not c for c in self._cards):
                    stale.hide()
                    stale.deleteLater()
                self._fav_cards[key] = card
            card.set_favorite(True)
            wanted.append(card)

        keep = {self._record_key(card.record) for card in wanted}
        for mod_id, card in list(self._fav_cards.items()):
            if mod_id in keep:
                continue
            if all(card is not c for c in self._cards):
                card.hide()
                card.deleteLater()
            self._fav_cards.pop(mod_id, None)
        self._sync_download_cards()
        return wanted

    def _clear_favorite_cards(self) -> None:
        for card in self._fav_cards.values():
            if all(card is not c for c in self._cards):
                card.hide()
                card.deleteLater()
        self._fav_cards.clear()

    # --------------------------------------------------------------- сетка
    def _visible_cards(self) -> list[ModCard]:
        cards = self._favorite_cards() if self._favorites_only else self._cards
        query = self._search.text().strip().casefold()
        if not query:
            return cards
        result = []
        for card in cards:
            rec = card.record
            haystack = " ".join(
                (rec.name, rec.author, rec.category, rec.subcategory)
            ).casefold()
            if query in haystack:
                result.append(card)
        return result

    def _columns(self) -> int:
        """Сколько карточек влезает в текущую ширину вьюпорта."""
        spacing = max(0, self._grid.horizontalSpacing())
        width = self._scroll.viewport().width()
        if width <= 0:
            # До первого показа окна вьюпорт ещё не имеет размера.
            width = max(0, self.width() - 40)
        per_card = ModCard.MIN_CARD_W + spacing
        return max(1, int(width) // per_card)

    def _card_width(self, cols: int) -> int:
        """Ширина карточки, при которой ряд заполняет вьюпорт без зазоров."""
        spacing = max(0, self._grid.horizontalSpacing())
        width = self._scroll.viewport().width()
        if width <= 0:
            width = max(0, self.width() - 40)
        available = width - spacing * (cols - 1)
        return max(ModCard.MIN_CARD_W, min(ModCard.MAX_CARD_W, available // cols))

    def _schedule_relayout(self) -> None:
        """Отложенная перестройка сетки при изменении размера окна."""
        self._relayout_timer.start()

    def _on_scroll_value(self, value: int) -> None:
        bar = self._scroll.verticalScrollBar()
        if bar.maximum() > 0 and value >= bar.maximum() - 280:
            self._autoload_if_needed()

    def _on_scroll_range(self, _minimum: int, maximum: int) -> None:
        # Контент короче вьюпорта — сразу догружаем следующую страницу,
        # чтобы внизу не оставалось пустого места.
        if maximum <= 0:
            QTimer.singleShot(0, self._autoload_if_needed)

    def _autoload_if_needed(self) -> None:
        """Догружает каталог, если пользователь у конца списка."""
        if (self._closing or self._exhausted() or self._catalog_error or self._favorites_only
                or (not self._catalog_started and not self._total)):
            return
        if self._loader is not None or self._search_worker is not None:
            return
        # Пустой локальный поиск не должен самопроизвольно листать весь API.
        if self._search.text().strip() and not self._search_mode and not self._layout_visible:
            return
        bar = self._scroll.verticalScrollBar()
        if bar.maximum() <= 0 or bar.value() >= bar.maximum() - 280:
            self._fetch()

    def eventFilter(self, obj, event):  # noqa: N802 (Qt API)
        if event.type() == QEvent.Type.Resize:
            if obj is self._scroll.viewport():
                self._schedule_relayout()
            elif obj is self._hero_scroll.viewport():
                QTimer.singleShot(0, self._resize_hero_holder)
        return super().eventFilter(obj, event)

    def _clear_cards(self) -> None:
        """Убирает старые карточки из сетки и освобождает их."""
        grid = self._grid
        while grid.count():
            item = grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        # Скрытые карточки избранного не находятся в сетке, но остаются
        # дочерними виджетами — освобождаем и их, иначе они копятся.
        for card in self._fav_cards.values():
            if all(card is not c for c in self._cards):
                card.hide()
                card.deleteLater()
        self._cards.clear()
        self._fav_cards.clear()
        self._layout_cols = 0
        self._layout_card_w = 0
        self._layout_visible = []

    def _relayout(self) -> None:
        grid = self._grid
        cards = self._visible_cards()
        cols = self._columns()
        card_w = self._card_width(cols)
        # Сначала подгоняем ширину всех карточек под колонку: обложки должны
        # быть крупными, а ряд — заполнять вьюпорт без пустых полос.
        for card in list(self._cards) + list(self._fav_cards.values()):
            card.set_card_width(card_w)
        # Пересобираем сетку только если изменилось число колонок, ширина
        # карточек или набор карточек. Иначе при каждом событии resize
        # карточки дёргались бы.
        if (
            cols == self._layout_cols
            and card_w == self._layout_card_w
            and cards == self._layout_visible
        ):
            return
        self._layout_cols = cols
        self._layout_card_w = card_w
        # Именно копия: _visible_cards() может вернуть сам список _cards, и
        # иначе при добавлении новых карточек «снимок» менялся бы вместе с ним.
        self._layout_visible = list(cards)

        while grid.count():
            grid.takeAt(0)
        for r in range(grid.rowCount()):
            grid.setRowStretch(r, 0)
        for c in range(grid.columnCount()):
            grid.setColumnStretch(c, 0)

        visible = {id(card) for card in cards}
        for card in list(self._cards) + list(self._fav_cards.values()):
            if id(card) not in visible:
                card.hide()

        for i, card in enumerate(cards):
            # Сначала добавляем в layout (виджет получает родителя), и только
            # потом показываем. Иначе карточка без родителя на миг становится
            # отдельным окном Windows — при смене фильтра/обновлении каталога
            # поверх интерфейса мелькало маленькое пустое окно.
            grid.addWidget(
                card,
                i // cols,
                i % cols,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            )
            card.show()
        rows = (len(cards) + cols - 1) // cols
        # Равномерно распределяем свободное место между колонками, чтобы
        # справа не оставалась одна большая пустая полоса.
        for c in range(cols):
            grid.setColumnStretch(c, 1)
        if rows:
            grid.setRowStretch(rows, 1)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._schedule_relayout()

    # -------------------------------------------------------------- превью
    def _load_preview(self, card: ModCard) -> None:
        request = QNetworkRequest(QUrl(card.record.preview_url))
        request.setHeader(
            QNetworkRequest.KnownHeaders.UserAgentHeader,
            f"DeadlockModManager/{__version__}",
        )
        reply = self._nam.get(request)
        reply.finished.connect(lambda r=reply, c=card: self._preview_done(r, c))

    def _preview_done(self, reply: QNetworkReply, card: ModCard) -> None:
        try:
            data = bytes(reply.readAll())
            error = reply.error()
        finally:
            reply.deleteLater()
        # В PyQt6 enum называется NoError; NoErrorError не существует и ронял
        # приложение при загрузке любого превью.
        if error != QNetworkReply.NetworkError.NoError or not data:
            return
        pixmap = QPixmap()
        if pixmap.loadFromData(data):
            try:
                card.set_preview(pixmap)
            except RuntimeError:
                # Карточку уже убрали при смене фильтра/обновлении каталога,
                # а ответ сети пришёл позже.
                pass

    # ------------------------------------------------------------ установка
    def _on_install_clicked(self, record: ModRecord) -> None:
        if self._record_key(record) in {(str(getattr(m, "model", "Mod")).casefold(), m.mod_id)
                                        for m in self._mods.list_installed()}:
            QMessageBox.information(
                self, "Уже установлено", f"«{record.name}» уже установлен."
            )
            return
        self._request_profile(record, None)

    @staticmethod
    def _record_key(record: ModRecord) -> tuple[str, int]:
        return record.model.casefold(), record.mod_id

    def _request_profile(self, record: ModRecord, file_id: int | None,
                         collection: bool = False) -> bool:
        """Клик сразу создаёт строку в FIFO, профиль загружается по очереди."""
        if self._closing:
            return False
        key = self._record_key(record)
        if any(self._record_key(e["ctx"][0]) == key for e in self._downloads.values()):
            self._notify(f"«{record.name}» уже в очереди.")
            return False
        return self._enqueue_download(record, {}, None, file_id, collection)

    def _enqueue_download(self, record: ModRecord, profile: dict,
                          file_item: ModFile | None, requested_file: int | None,
                          collection: bool) -> bool:
        if self._closing:
            return False
        if not self._downloads:
            self._batch_success = self._batch_failed = False
        self._download_seq += 1
        token = self._download_seq
        self._downloads[token] = {
            "ctx": (record, profile, file_item),
            "requested_file": requested_file,
            "worker": None,
            "state": "queued",
            "done": False, "failed": False, "cancelled": False,
            "collection": collection, "bytes": 0, "total": 0, "speed": 0.0,
            "time": time.monotonic(),
        }
        self._card_failures.pop(self._record_key(record), None)
        self._card_cancelled.discard(self._record_key(record))
        if self._downloads_panel is not None:
            self._downloads_panel.enqueue(token, profile.get("name") or record.name,
                                         size=file_item.size if file_item else 0,
                                         identity=self._record_key(record) if record.mod_id else None)
        self._sync_download_cards()
        self.queue_changed.emit(len(self._downloads))
        # Не начинаем внутри обработчика клика — очередь сначала видна в UI.
        QTimer.singleShot(0, self._pump_download_queue)
        return True

    def _pump_download_queue(self) -> None:
        if self._closing or self._active_download is not None:
            return
        if not self._downloads:
            if (self._settings.launch_after_install and self._batch_success
                and not self._batch_failed and not self._collection_running
                and self._mods.mods_search_path_enabled()):
                self._batch_success = False
                steam.launch_game()
            return
        token, entry = next(iter(self._downloads.items()))
        self._active_download = token
        record, profile, file_item = entry["ctx"]
        if self._downloads_panel is not None:
            self._downloads_panel.start(token, profile.get("name") or record.name)
        if file_item is not None:
            self._begin_file_download(token)
            return
        entry["state"] = "preparing"
        self._sync_download_cards()
        if self._downloads_panel is not None:
            self._downloads_panel.stage(token, "Получаем список файлов…")
        fn = (self._client.get_sound_profile if record.model.casefold() == "sound"
              else self._client.get_mod_profile)
        worker = ApiWorker(fn, record.mod_id, parent=self)
        entry["worker"] = worker
        worker.ok.connect(lambda result, t=token: self._on_queued_profile(t, result))
        worker.err.connect(lambda message, t=token: self._on_queued_profile_error(t, message))
        worker.finished.connect(lambda t=token, w=worker: self._on_queued_profile_finished(t, w), Qt.ConnectionType.QueuedConnection)
        worker.start()

    def _on_queued_profile(self, token: int, profile: dict) -> None:
        entry = self._downloads.get(token)
        if entry is not None and not entry["cancelled"]:
            entry["profile_result"] = profile

    def _resolve_queued_profile(self, token: int, profile: dict) -> None:
        entry = self._downloads.get(token)
        if not entry or entry["cancelled"] or self._closing:
            return
        record, _, _ = entry["ctx"]
        files: list[ModFile] = profile.get("files") or []
        if not files:
            self._on_queued_profile_error(token, "У этого мода нет файлов для скачивания.")
            return
        requested = entry["requested_file"]
        if requested is not None:
            target = next((f for f in files if f.file_id == requested), None)
            if target is None and entry["collection"]:
                target = files[0]
            if target is None:
                self._on_queued_profile_error(token, "Выбранный файл больше недоступен.")
                return
        elif len(files) == 1 or entry["collection"]:
            target = files[0]
        else:
            if self._downloads_panel is not None:
                self._downloads_panel.stage(token, "Выберите вариант файла…")
            target = self._choose_file(profile.get("name") or record.name, files,
                                       is_sound=record.model.casefold() == "sound")
        if entry["cancelled"] or self._closing or target is None:
            entry["cancelled"] = True
            return
        if any(t != token and e["ctx"][2] is not None and
               e["ctx"][2].file_id == target.file_id for t, e in self._downloads.items()):
            self._on_queued_profile_error(token, "Этот файл уже находится в очереди.")
            return
        entry["ctx"] = (record, profile, target)
        if self._downloads_panel is not None:
            self._downloads_panel.set_details(token, profile.get("name") or record.name,
                                              target.size, f"{target.name} · {target.check_label()}")

    def _on_queued_profile_error(self, token: int, message: str) -> None:
        entry = self._downloads.get(token)
        if not entry or entry["cancelled"]:
            return
        entry["failed"] = True
        record, _, _ = entry["ctx"]
        text = self._friendly_error(message)
        self._card_failures[self._record_key(record)] = text
        self._notify(f"Не удалось получить файлы «{record.name}»: {text}", ms=10000)
        if self._downloads_panel is not None:
            self._downloads_panel.fail(token, text,
                retry=lambda r=record, f=entry.get("requested_file"): self._request_profile(r, f))

    def _on_queued_profile_finished(self, token: int, worker) -> None:
        entry = self._downloads.get(token)
        self._retire_worker(worker)
        if not entry:
            return
        entry["worker"] = None
        # Диалог выбора открываем лишь после finished: иначе вложенный Qt
        # event loop мог обработать finished до выбора файла.
        if not entry["failed"] and not entry["cancelled"] and not self._closing:
            result = entry.pop("profile_result", None)
            if isinstance(result, dict):
                self._resolve_queued_profile(token, result)
            else:
                self._on_queued_profile_error(token, "Не удалось получить файл.")
        if entry["failed"] or entry["cancelled"] or self._closing or entry["ctx"][2] is None:
            self._on_download_finished(token)
        else:
            self._begin_file_download(token)

    def _choose_file(
        self, mod_name: str, files: list[ModFile], is_sound: bool = False
    ) -> ModFile | None:
        """Выбор варианта мода: список с переносом длинных имён и прокруткой."""
        dialog = QDialog(self)
        dialog.setWindowTitle("Выбор файла звука" if is_sound else "Выбор файла мода")
        dialog.setSizeGripEnabled(True)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        title = QLabel(
            f"{'Файлы звука' if is_sound else 'Файлы мода'} «{mod_name}»:"
        )
        title.setObjectName("h2")
        title.setWordWrap(True)
        layout.addWidget(title)

        hint = QLabel(
            "Выберите один файл — это версия мода. Двойной клик тоже выбирает."
        )
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        listing = QListWidget()
        listing.setWordWrap(True)
        listing.setSpacing(2)
        # При изменении ширины окна пересчитываем высоту строк: длинные имена
        # переносятся, а не обрезаются многоточием.
        listing.setResizeMode(QListView.ResizeMode.Adjust)
        listing.setTextElideMode(Qt.TextElideMode.ElideNone)
        listing.setMinimumHeight(160)
        listing.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        listing.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        # Свой делегат считает высоту строки по перенесённому тексту.
        listing.setItemDelegate(_WrappingItemDelegate(listing))
        for file_item in files:
            item = QListWidgetItem(
                f"{_soft_wrap(file_item.name)}\n"
                f"{human_size(file_item.size)} · скачиваний: {file_item.downloads}\n"
                f"{file_item.check_label()} (не проверка совместимости)"
            )
            item.setData(Qt.ItemDataRole.UserRole, file_item)
            item.setToolTip(f"{file_item.name}\n{file_item.check_label()}\nСовместимость с текущей игрой не гарантирована.")
            listing.addItem(item)
        if files:
            listing.setCurrentRow(0)
        layout.addWidget(listing, 1)

        row = QHBoxLayout()
        row.addStretch(1)
        choose = QPushButton("Установить")
        choose.setObjectName("primary")
        cancel = QPushButton("Отмена")
        cancel.setObjectName("danger")
        row.addWidget(choose)
        row.addWidget(cancel)
        layout.addLayout(row)

        chosen: list[ModFile | None] = [None]

        def accept_current() -> None:
            item = listing.currentItem()
            if item is None:
                return
            chosen[0] = item.data(Qt.ItemDataRole.UserRole)
            dialog.accept()

        choose.clicked.connect(accept_current)
        listing.itemDoubleClicked.connect(lambda _item: accept_current())
        cancel.clicked.connect(dialog.reject)

        rows = max(1, min(len(files), 6))
        dialog.resize(640, min(680, 220 + rows * 58))
        dialog.setMinimumSize(420, 260)
        dialog.exec()
        return chosen[0]

    # ------------------------------------------------------------- сборки
    def open_import_dialog(self, prefill: str = "") -> None:
        """Окно импорта сборки: вставить текст/ссылку и скачать всё подряд."""
        if not prefill:
            # Если игрок уже скопировал сборку, подставляем её сразу.
            clipboard = QApplication.clipboard().text()
            if parse_collection(clipboard):
                prefill = clipboard
        dialog = QDialog(self)
        dialog.setWindowTitle("Импорт сборки модов")
        dialog.setSizeGripEnabled(True)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        title = QLabel("Вставьте сборку")
        title.setObjectName("h2")
        layout.addWidget(title)

        hint = QLabel(
            "Сборка — это текст или ссылка от другого игрока. Менеджер "
            "скачает и установит все моды по очереди; прогресс будет внизу "
            "окна. Уже установленные моды пропускаются."
        )
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        editor = QPlainTextEdit()
        editor.setPlaceholderText(
            "Вставьте сюда текст сборки или ссылку "
            "deadlock-mod-manager://collection/…"
        )
        editor.setMinimumHeight(120)
        editor.setMaximumHeight(180)
        if prefill:
            editor.setPlainText(prefill)
        layout.addWidget(editor)

        info = QLabel()
        info.setObjectName("dim")
        info.setWordWrap(True)
        layout.addWidget(info)

        preview = QListWidget()
        preview.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection
        )
        preview.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        preview.setWordWrap(True)
        preview.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        preview.setMinimumHeight(120)
        layout.addWidget(preview, 1)

        installed = {
            (mod.model.casefold(), mod.mod_id): mod.file_id
            for mod in self._mods.list_installed()
            if mod.mod_id is not None
        }
        state: dict[str, list[CollectionItem]] = {"items": []}

        def refresh() -> None:
            items = parse_collection(editor.toPlainText())
            state["items"] = items
            preview.clear()
            already = 0
            for item in items:
                noun = "Звук" if item.model.casefold() == "sound" else "Мод"
                bits = [item.title]
                if item.category:
                    bits.append(item.category)
                if item.key in installed and (
                    item.file_id is None
                    or installed[item.key] == item.file_id
                ):
                    already += 1
                    bits.append("уже установлен")
                preview.addItem(f"{noun} · " + " · ".join(bits))
            if not editor.toPlainText().strip():
                info.setText("Сборка пока не вставлена.")
            elif not items:
                info.setText(
                    "Не удалось распознать сборку. Скопируйте текст целиком — "
                    "вместе со строками, которые начинаются с «#»."
                )
            else:
                text = f"Модов в сборке: {len(items)}"
                if already:
                    text += f" · уже установлено: {already}"
                info.setText(text)
            start.setEnabled(bool(items))

        row = QHBoxLayout()
        row.addStretch(1)
        start = QPushButton("Скачать все")
        start.setObjectName("primary")
        cancel = QPushButton("Отмена")
        cancel.setObjectName("danger")
        row.addWidget(start)
        row.addWidget(cancel)
        layout.addLayout(row)

        chosen: list[CollectionItem] = []

        def accept() -> None:
            if not state["items"]:
                return
            chosen.extend(state["items"])
            dialog.accept()

        editor.textChanged.connect(refresh)
        start.clicked.connect(accept)
        cancel.clicked.connect(dialog.reject)
        refresh()

        dialog.resize(680, 560)
        dialog.setMinimumSize(480, 420)
        dialog.exec()
        if chosen:
            self.install_collection(chosen)

    def install_collection(self, items: list[CollectionItem]) -> None:
        """Ставит сборку в очередь: по одному моду, без ручных окон выбора."""
        items = [item for item in items if item.mod_id > 0]
        if not items:
            return
        if self._collection_running:
            self._notify("Сборка уже устанавливается — дождитесь окончания.")
            return
        unique: list[CollectionItem] = []
        seen: set[tuple[str, int]] = set()
        for item in items:
            if item.key in seen:
                continue
            seen.add(item.key)
            unique.append(item)
        installed = {
            (mod.model.casefold(), mod.mod_id): mod.file_id
            for mod in self._mods.list_installed()
            if mod.mod_id is not None
        }

        def already_present(item: CollectionItem) -> bool:
            if item.key not in installed:
                return False
            current = installed[item.key]
            # Если в сборке указан конкретный файл, а установлен другой —
            # это обновление мода, а не повод пропустить его.
            return item.file_id is None or current == item.file_id

        pending = [item for item in unique if not already_present(item)]
        skipped = len(unique) - len(pending)
        if not pending:
            self._notify("Все моды из сборки уже установлены.", ms=12000)
            return
        self._collection_queue = pending
        self._collection_total = len(pending)
        self._collection_done = 0
        self._collection_ok = 0
        self._collection_skipped = skipped
        self._collection_failed = []
        self._collection_running = True
        self._notify(
            f"Сборка: {len(pending)} модов, начинаю установку…", ms=15000
        )
        self._install_next_collection_item()

    def _install_next_collection_item(self) -> None:
        """Добавляет всю сборку в ту же видимую очередь; без окон выбора."""
        if not self._collection_running:
            return
        while self._collection_queue:
            item = self._collection_queue.pop(0)
            record = ModRecord(mod_id=item.mod_id, name=item.title, model=item.model,
                               author=item.author, category=item.category)
            if not self._request_profile(record, item.file_id, collection=True):
                self._collection_done += 1
                self._collection_skipped += 1
        if self._collection_done >= self._collection_total:
            self._finish_collection()

    def _advance_collection(self, entry: dict) -> None:
        if not entry.get("collection"):
            return
        self._collection_done += 1
        if entry.get("done") and not entry.get("failed"):
            self._collection_ok += 1
        else:
            self._collection_failed.append(entry["ctx"][0].name)
        if self._collection_done >= self._collection_total:
            self._finish_collection()
        else:
            self._notify(f"Сборка: {self._collection_ok} из {self._collection_total} установлено…")

    def _finish_collection(self) -> None:
        self._collection_running = False
        text = (
            f"Сборка готова: {self._collection_ok} из "
            f"{self._collection_total} установлено."
        )
        if self._collection_skipped:
            text += f" Уже были: {self._collection_skipped}."
        if self._collection_failed:
            failed = ", ".join(self._collection_failed[:4])
            if len(self._collection_failed) > 4:
                failed += f" и ещё {len(self._collection_failed) - 4}"
            text += f" Не удалось: {failed}."
        self._notify(text, ms=25000)

    def has_install_work(self) -> bool:
        """Не начинать игровую сессию/ремонт до окончания установки."""
        return bool(self._downloads or self._collection_running)

    def _is_downloading(self, file_id: int) -> bool:
        """Идёт ли уже скачивание этого файла (file_id уникален)."""
        return any(
            entry["ctx"][2] is not None and entry["ctx"][2].file_id == file_id
            for entry in self._downloads.values()
        )

    def set_downloads_panel(self, panel) -> None:
        """Подключает общую панель загрузок из главного окна."""
        self._downloads_panel = panel
        if panel is not None:
            panel.cancel_requested.connect(self.cancel_download)

    def cancel_download(self, token: int) -> None:
        entry = self._downloads.get(token)
        if entry is None:
            return
        entry["cancelled"] = True
        worker = entry.get("worker")
        if worker is not None and isinstance(worker, DownloadWorker):
            worker.cancel()
        elif token != self._active_download:
            self._on_download_finished(token)
        # Профиль выполняется в фоне; после его завершения не начнём скачивание.

    def _start_download(self, record: ModRecord, profile: dict,
                        file_item: ModFile, collection: bool = False) -> bool:
        if (self._is_downloading(file_item.file_id) or (record.mod_id and
                any(self._record_key(e["ctx"][0]) == self._record_key(record)
                    for e in self._downloads.values()))):
            self._notify(f"«{record.name}» уже в очереди.")
            return False
        return self._enqueue_download(record, profile, file_item, file_item.file_id, collection)

    def _begin_file_download(self, token: int) -> None:
        entry = self._downloads.get(token)
        if not entry or self._closing or entry["cancelled"]:
            self._on_download_finished(token)
            return
        record, profile, file_item = entry["ctx"]
        name = safe_filename(file_item.name, fallback=f"mod_{file_item.file_id}.vpk")
        dest = app_data_dir() / "downloads" / str(file_item.file_id) / name
        entry["state"] = "downloading"
        entry["time"] = time.monotonic()
        if self._downloads_panel is not None:
            self._downloads_panel.set_details(token, profile.get("name") or record.name,
                                              file_item.size, f"{file_item.name} · {file_item.check_label()}")
            self._downloads_panel.stage(token, "Подключение к серверу…")
        worker = DownloadWorker(self._client, file_item.download_url, dest,
                                expected_md5=file_item.md5, parent=self)
        entry["worker"] = worker
        worker.progress.connect(lambda done, total, t=token: self._on_download_progress(t, done, total))
        worker.done.connect(lambda path, t=token: self._on_downloaded(t, path))
        worker.err.connect(lambda message, t=token: self._on_download_error(t, message))
        worker.finished.connect(lambda t=token: self._on_download_finished(t), Qt.ConnectionType.QueuedConnection)
        self._sync_download_cards()
        worker.start()

    def _on_download_progress(self, token: int, done: int, total: int) -> None:
        entry = self._downloads.get(token)
        if entry is None or entry.get("cancelled"):
            return
        now = time.monotonic()
        dt = now - entry["time"]
        if dt >= 0.25 or not entry["speed"]:
            entry["speed"] = max(0.0, (done - entry.get("sample_bytes", 0)) / max(dt, 0.001))
            entry["sample_bytes"], entry["time"] = done, now
        entry["bytes"], entry["total"] = done, total
        if self._downloads_panel is not None:
            self._downloads_panel.progress(token, done, total)
        self._sync_download_cards()

    def _sync_download_cards(self) -> None:
        """Состояние не зависит от того, какая страница каталога открыта."""
        pending = {}
        position = 0
        for e in self._downloads.values():
            if e.get("state") == "queued":
                position += 1
                idx = position
            else:
                idx = 0
            pending[self._record_key(e["ctx"][0])] = (idx, e)
        for card in list(self._cards) + list(self._fav_cards.values()):
            key = self._record_key(card.record)
            if key in pending:
                idx, e = pending[key]
                state = e.get("state", "downloading")
                render = (state, e.get("bytes", 0), e.get("total", 0),
                          e.get("speed", 0.0), idx, "")
            elif key in self._card_failures:
                render = ("failed", 0, 0, 0.0, 0, self._card_failures[key])
            elif key in self._card_cancelled:
                render = ("cancelled", 0, 0, 0.0, 0, "")
            else:
                render = ("idle", 0, 0, 0.0, 0, "")
            if getattr(card, "_last_queue_render", None) != render:
                card._last_queue_render = render
                card.set_download_state(*render)

    def _friendly_error(self, message: str) -> str:
        """Переводит технический текст ошибки в понятную подсказку."""
        text = (message or "").strip()
        low = text.casefold()
        if "отмен" in low:
            return "Загрузка отменена."
        if "контрольная сумма" in low or "не полностью" in low:
            return "Файл скачался с ошибкой. Нажмите «Повторить»."
        if "403" in low or "404" in low or "410" in low:
            return (
                "GameBanana не отдал файл (HTTP-ошибка). Возможно, автор "
                "удалил файл или сайт временно недоступен."
            )
        if "429" in low or "слишком много" in low:
            return "GameBanana ограничил частоту загрузок. Подождите минуту."
        if "недостаточно места" in low or "no space" in low or "errno 28" in low:
            return "На диске закончилось место для скачивания."
        if (
            "winerror 32" in low
            or "being used by another process" in low
            or "используется другим процессом" in low
        ):
            return (
                "Файл занят другой программой. Закройте Deadlock (и окно "
                "папки модов) и повторите."
            )
        if "99 модов" in low or ("99 " in low and "addons" in low):
            return (
                "В папке addons уже 99 модов — игра не увидит новый. "
                "Удалите ненужные моды на странице «Установленные»."
            )
        if (
            "не удалось распаковать" in low
            or "архив поврежд" in low
            or "not a zip file" in low
            or "badzip" in low
        ):
            return (
                "Архив повреждён или не поддерживается. Скачайте файл "
                "заново; для .rar/.7z может понадобиться 7-Zip."
            )
        if (
            "errno 13" in low
            or "permission" in low
            or "отказано в доступе" in low
            or "access is denied" in low
        ):
            return (
                "Нет доступа к папке игры. Закройте Deadlock и повторите "
                "(или запустите менеджер от имени администратора)."
            )
        if "сеть" in low or "timeout" in low or "connection" in low:
            return "Нет связи с GameBanana. Проверьте интернет и повторите."
        return text or "Неизвестная ошибка загрузки."

    def _retry_download(
        self, record: ModRecord, profile: dict, file_item: ModFile
    ) -> None:
        self._start_download(record, profile, file_item)

    def _on_download_finished(self, token: int) -> None:
        entry = self._downloads.pop(token, None)
        if entry is None:
            return
        worker = entry.get("worker")
        if worker is not None:
            self._retire_worker(worker)
        if self._active_download == token:
            self._active_download = None
        self._batch_success |= bool(entry.get("done") and not entry.get("failed") and not entry.get("cancelled"))
        self._batch_failed |= bool(entry.get("failed") or entry.get("cancelled"))
        if entry.get("cancelled"):
            self._card_cancelled.add(self._record_key(entry["ctx"][0]))
        if entry.get("collection"):
            self._advance_collection(entry)
        panel = self._downloads_panel
        if panel is not None:
            if entry.get("cancelled"):
                panel.cancelled(token)
            elif not entry.get("failed"):
                panel.finish(token, entry.get("install_notice") or ("Установлено" if entry.get("done") else "Скачано"))
        self._sync_download_cards()
        self.queue_changed.emit(len(self._downloads))
        if not self._closing:
            QTimer.singleShot(0, self._pump_download_queue)

    def _on_download_error(self, token: int, message: str) -> None:
        entry = self._downloads.get(token)
        if entry is None:
            return
        worker = entry.get("worker")
        cancelled = bool(entry.get("cancelled") or (worker is not None and worker.was_cancelled))
        if cancelled:
            entry["cancelled"] = True
            return
        entry["failed"] = True
        text = self._friendly_error(message)
        self._card_failures[self._record_key(entry["ctx"][0])] = text
        logger.warning("Ошибка загрузки «%s»: %s", entry["ctx"][0].name, message)
        self._notify(f"Ошибка загрузки: {text}", ms=12000)
        if self._downloads_panel is not None:
            record, profile, file_item = entry["ctx"]
            self._downloads_panel.fail(
                token,
                text,
                retry=lambda r=record, p=profile, f=file_item: self._retry_download(
                    r, p, f
                ),
            )

    def _on_downloaded(self, token: int, path: Path) -> None:
        entry = self._downloads.get(token)
        if entry is None or self._closing or entry.get("cancelled"):
            return
        record, profile, file_item = entry["ctx"]
        entry["state"] = "installing"
        self._sync_download_cards()
        if self._downloads_panel is not None:
            self._downloads_panel.stage(token, "Установка мода…")
        entry["done"] = True

        meta = {
            "mod_id": record.mod_id or None,
            "model": record.model,
            "category": record.category,
            "mod_name": profile.get("name") or record.name,
            "author": profile.get("author") or record.author,
            "preview_url": profile.get("preview_url") or record.preview_url or "",
            "file_id": file_item.file_id,
            "source_name": file_item.name,
            "source_md5": file_item.md5,
            "source_date_added": file_item.date_added,
            "source_version": profile.get("version") or record.version,
            "installed_at": time.strftime("%Y-%m-%d %H:%M"),
        }
        try:
            if steam.is_game_running(self._settings.game_process_name):
                raise ModError("Закройте Deadlock перед установкой модов.")
            self._mods.prepare_game_folder()
            if self._mods.is_vanilla_active():
                raise ModError("Дождитесь окончания запуска без модов или восстановите моды перед установкой.")
            installed = self._mods.install_download(path, meta)
        except ModError as exc:
            entry["failed"] = True
            entry["done"] = False
            text = self._friendly_error(str(exc))
            self._card_failures[self._record_key(record)] = text
            logger.warning("Ошибка установки «%s»: %s", record.name, exc)
            self._notify(f"Ошибка установки: {text}", ms=12000)
            if self._downloads_panel is not None:
                self._downloads_panel.fail(
                    token,
                    f"Не удалось установить: {text}",
                    retry=lambda r=record, p=profile, f=file_item: (
                        self._retry_download(r, p, f)
                    ),
                )
            return
        if not installed:
            entry["failed"] = True
            entry["done"] = False
            if record.model.casefold() == "sound":
                reason = (
                    "В архиве нет .vpk — звук не установить напрямую. "
                    "Проверьте, что файл звука обновлён автором."
                )
            else:
                reason = (
                    "В архиве нет .vpk — это не мод Deadlock или файл "
                    "скачался не полностью."
                )
            self._card_failures[self._record_key(record)] = reason
            if self._downloads_panel is not None:
                self._downloads_panel.fail(
                    token,
                    reason,
                    retry=lambda r=record, p=profile, f=file_item: (
                        self._retry_download(r, p, f)
                    ),
                )
            return

        names = ", ".join(item.file_name for item in installed[:4])
        if len(installed) > 4:
            names += f" и ещё {len(installed) - 4}"
        # Steam заменяет gameinfo.gi при обновлениях — без строки
        # citadel/addons установленный мод просто не загрузится.
        try:
            fixed = self._mods.ensure_mods_search_path()
        except ModError as exc:
            self._error_label.setText(
                f"Мод установлен, но addons не включён в gameinfo.gi: {exc}"
            )
            self._error_label.show()
            entry["install_notice"] = "Установлен · требуется ремонт папки"
            self._batch_failed = True
        else:
            if fixed:
                names += " · addons включён в gameinfo.gi"
        self._notify(
            f"Установлен «{profile.get('name') or record.name}»: {names}",
            ms=12000,
        )
        self._mark_installed(record.mod_id, record.model)
        self.installed_changed.emit()

    def _notify(self, text: str, ms: int = 8000) -> None:
        """Ненавязчивое сообщение внизу каталога (не блокирует интерфейс)."""
        self._notify_seq += 1
        seq = self._notify_seq
        self._notify_label.setText(text)
        QTimer.singleShot(ms, lambda s=seq: self._clear_notify(s))

    def _clear_notify(self, seq: int) -> None:
        if seq == self._notify_seq:
            self._notify_label.clear()

    def _mark_installed(self, mod_id: int | None, model: str = "Mod") -> None:
        for card in list(self._cards) + list(self._fav_cards.values()):
            if self._record_key(card.record) == (model.casefold(), mod_id):
                card.set_installed(True)

    def sync_installed_state(self) -> None:
        """Обновляет кнопки «Установлен» после изменений на вкладке модов."""
        installed_ids = {
            (str(getattr(mod, "model", "Mod")).casefold(), mod.mod_id)
            for mod in self._mods.list_installed() if mod.mod_id is not None
        }
        for card in list(self._cards) + list(self._fav_cards.values()):
            card.set_installed(self._record_key(card.record) in installed_ids)
        self._sync_download_cards()

    # ------------------------------------------- ссылки «в 1 клик» (mmdl://)
    def handle_mmdl_url(self, url: str) -> bool:
        """Установка мода по ссылке deadlock-mod-manager:… (протокол GameBanana).

        Возвращает True, если ссылка распознана и установка запущена.
        """
        parsed = parse_mmdl_url(url)
        if parsed is None:
            return False
        file_id, mod_id = parsed
        if mod_id is None:
            stub_record = ModRecord(mod_id=0, name=f"Файл {file_id} с GameBanana")
            stub_profile = {
                "mod_id": 0,
                "name": f"Файл {file_id} с GameBanana",
                "author": "",
                "files": [
                    ModFile(
                        file_id=file_id,
                        name=f"gamebanana_{file_id}.vpk",
                        size=0,
                        download_url=self._client.file_url_by_id(file_id),
                    )
                ],
            }
            self._start_download(stub_record, stub_profile, stub_profile["files"][0])
            return True

        model = parse_mmdl_model(url)
        stub_record = ModRecord(
            mod_id=mod_id,
            name=(
                f"{'Звук' if model.casefold() == 'sound' else 'Мод'} "
                f"{mod_id} (ссылка GameBanana)"
            ),
            model=model,
        )
        if not self._request_profile(stub_record, file_id):
            QMessageBox.information(
                self,
                "Подождите",
                "Дождитесь завершения текущей операции и повторите ссылку.",
            )
        return True

    # ------------------------------------------------------------- остановка
    def shutdown(self) -> None:
        """Останавливает фоновые операции при выходе из приложения."""
        self._closing = True
        self._initial_catalog_timer.stop()
        self._categories_timer.stop()
        self._relayout_timer.stop()
        self._pending_refresh = False
        self._pending_search = None
        self._collection_queue.clear()
        self._collection_running = False
        for entry in self._downloads.values():
            worker = entry.get("worker")
            if worker is not None and isinstance(worker, DownloadWorker):
                worker.cancel()
        # Дожидаемся всех дочерних потоков, даже тех, чьи finished-сигналы
        # уже поставлены в очередь и ссылки на текущие запросы были сняты.
        workers = self.findChildren(QThread)
        for worker in workers:
            if isinstance(worker, DownloadWorker):
                worker.cancel()
            worker.requestInterruption()
        for worker in workers:
            if not worker.wait(5000):
                worker.terminate()
                worker.wait()
        self._nam.clearAccessCache()
