# -*- coding: utf-8 -*-
"""Страница каталога модов: лента GameBanana, поиск, установка."""
from __future__ import annotations

import time
from pathlib import Path

from PyQt6.QtCore import QEvent, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkDiskCache,
    QNetworkReply,
    QNetworkRequest,
)
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from dlmm import __version__
from dlmm.api.gamebanana import (
    CatalogCategory,
    ModFile,
    ModRecord,
    parse_mmdl_url,
    safe_filename,
)
from dlmm.config import MOD_CATEGORIES, MOD_SORTS, app_data_dir
from dlmm.core import steam
from dlmm.core.mods import ModError
from dlmm.ui.widgets import (
    DownloadDialog,
    FlowLayout,
    ModCard,
    human_count,
    human_size,
)
from dlmm.ui.workers import ApiWorker, CatalogLoader, DownloadWorker, SearchLoader

_SKINS_ID = next(
    (cat_id for _label, name, cat_id in MOD_CATEGORIES if name == "Skins"), 0
)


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


class ModsPage(QWidget):
    """Каталог модов Deadlock с GameBanana (Game ID 20948)."""

    installed_changed = pyqtSignal()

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
        self._profile_worker: ApiWorker | None = None
        self._profile_record: ModRecord | None = None
        self._download_worker: DownloadWorker | None = None
        self._download_dialog: DownloadDialog | None = None
        self._download_ctx: tuple[ModRecord, dict, ModFile] | None = None
        self._pending_file_id: int | None = None  # для установки по ссылке 1-клик

        # --- фильтры каталога (как на deadlockru.ru)
        self._sort = MOD_SORTS[0][1]
        self._category_id: int | None = None
        self._hero_id: int | None = None
        self._heroes: list[CatalogCategory] | None = None
        self._hero_panel_open = False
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
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(10)

        # --- шапка
        head = QHBoxLayout()
        titles = QVBoxLayout()
        title = QLabel("Каталог модов")
        title.setObjectName("h2")
        titles.addWidget(title)
        titles.addStretch(1)
        head.addLayout(titles)
        head.addStretch(1)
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
        fl.setContentsMargins(14, 8, 14, 10)
        fl.setSpacing(8)

        sort_row = QHBoxLayout()
        sort_row.setSpacing(18)
        for label, alias in MOD_SORTS:
            btn = QPushButton(label)
            btn.setObjectName("tab")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, a=alias: self._set_sort(a))
            self._sort_buttons[alias] = btn
            sort_row.addWidget(btn)
        sort_row.addStretch(1)
        self._reset_btn = QPushButton("Сбросить фильтры")
        self._reset_btn.setObjectName("gold")
        self._reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reset_btn.clicked.connect(self._reset_filters)
        self._reset_btn.hide()
        sort_row.addWidget(self._reset_btn)
        fl.addLayout(sort_row)

        category_flow = FlowLayout(h_spacing=8, v_spacing=8)
        for label, _name, cat_id in MOD_CATEGORIES:
            btn = QPushButton(label)
            btn.setObjectName("chip")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, c=cat_id: self._set_category(c))
            self._category_buttons[cat_id] = btn
            category_flow.addWidget(btn)
        fl.addLayout(category_flow)

        self._hero_toggle = QPushButton("Герои  ·  развернуть")
        self._hero_toggle.setObjectName("heroToggle")
        self._hero_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hero_toggle.clicked.connect(self._toggle_heroes)
        fl.addWidget(self._hero_toggle)

        self._hero_scroll = QScrollArea()
        self._hero_scroll.setObjectName("heroScroll")
        self._hero_scroll.setWidgetResizable(True)
        self._hero_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._hero_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._hero_scroll.setFixedHeight(184)
        self._hero_scroll.hide()
        self._hero_holder = QWidget()
        self._hero_flow = FlowLayout(self._hero_holder, h_spacing=8, v_spacing=8)
        self._hero_scroll.setWidget(self._hero_holder)
        fl.addWidget(self._hero_scroll)

        root.addWidget(filters)

        # --- сетка карточек
        self._grid_holder = QWidget()
        self._grid = QGridLayout(self._grid_holder)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(10)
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
        QTimer.singleShot(150, self.refresh)
        QTimer.singleShot(450, self._load_categories)

    # ------------------------------------------------------------- каталог
    def refresh(self) -> None:
        """Сбрасывает каталог и грузит первую страницу с текущими фильтрами."""
        if self._loader is not None and self._loader.isRunning():
            self._pending_refresh = True
            return
        if self._search_worker is not None and self._search_worker.isRunning():
            self._pending_refresh = True
            return
        if self._search.text():
            # «Обновить» и смена фильтра возвращают полноценный каталог,
            # а не срез по старому поисковому запросу.
            self._search.blockSignals(True)
            self._search.clear()
            self._search.blockSignals(False)
        self._pending_search = None
        self._pending_refresh = False
        self._search_mode = False
        self._search_query = ""
        self._search_page = 0
        self._no_more = False
        self._clear_cards()
        self._page = 0
        self._total = 0
        self._scroll.verticalScrollBar().setValue(0)
        self._relayout()
        self._fetch()

    # ------------------------------------------------------------- фильтры
    def _clear_search_mode(self) -> None:
        """Выход из глобального поиска при выборе фильтра."""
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
        self._category_id = int(cat_id) or None
        # Герои — это подкатегории «Скинов», с другой категорией несовместимы.
        if self._category_id != _SKINS_ID:
            self._hero_id = None
        self._sync_filter_buttons()
        self.refresh()

    def _set_hero(self, hero_id: int) -> None:
        self._clear_search_mode()
        self._hero_id = int(hero_id) or None
        if self._hero_id:
            self._category_id = _SKINS_ID
        self._sync_filter_buttons()
        self.refresh()

    def _reset_filters(self) -> None:
        self._clear_search_mode()
        self._sort = MOD_SORTS[0][1]
        self._category_id = None
        self._hero_id = None
        self._sync_filter_buttons()
        self.refresh()

    def _active_filter_label(self) -> str:
        if not (
            self._category_id
            or self._hero_id
            or self._sort != MOD_SORTS[0][1]
        ):
            return ""
        parts: list[str] = []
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
            selected = self._category_id is None if cat_id == 0 else cat_id == self._category_id
            btn.setChecked(selected)
        for hero_id, btn in self._hero_buttons.items():
            selected = self._hero_id is None if hero_id == 0 else hero_id == self._hero_id
            btn.setChecked(selected)
        if self._hero_toggle is not None:
            arrow = "свернуть" if self._hero_panel_open else "развернуть"
            count = len(self._heroes or [])
            suffix = (
                f"  ·  {count} {_plural(count, 'герой', 'героя', 'героев')}"
                if count
                else ""
            )
            chosen = f"  ·  {self._hero_name()}" if self._hero_id else ""
            self._hero_toggle.setText(f"Герои  ·  {arrow}{suffix}{chosen}")
        active = bool(
            self._category_id
            or self._hero_id
            or self._sort != MOD_SORTS[0][1]
        )
        self._reset_btn.setVisible(active)

    def _load_categories(self) -> None:
        if self._categories_worker is not None:
            return
        worker = ApiWorker(self._client.get_categories, parent=self)
        self._categories_worker = worker
        worker.ok.connect(self._on_categories)
        worker.err.connect(lambda _msg: None)  # счётчики — необязательный бонус
        worker.finished.connect(self._on_categories_finished)
        worker.start()

    def _on_categories(self, categories: list) -> None:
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
            self._categories_worker.deleteLater()
            self._categories_worker = None

    def _toggle_heroes(self) -> None:
        self._hero_panel_open = not self._hero_panel_open
        if self._hero_panel_open and self._heroes is None:
            self._load_heroes()
        if self._hero_scroll is not None:
            self._hero_scroll.setVisible(self._hero_panel_open)
        self._sync_filter_buttons()

    def _load_heroes(self) -> None:
        if self._heroes_worker is not None or not _SKINS_ID:
            return
        worker = ApiWorker(self._client.get_subcategories, _SKINS_ID, parent=self)
        self._heroes_worker = worker
        worker.ok.connect(self._on_heroes)
        worker.err.connect(self._on_heroes_error)
        worker.finished.connect(self._on_heroes_finished)
        worker.start()

    def _on_heroes(self, heroes: list) -> None:
        self._heroes = [h for h in heroes if isinstance(h, CatalogCategory)]
        self._populate_heroes()

    def _on_heroes_error(self, _message: str) -> None:
        # Панель остаётся открытой, но без героев — каталог при этом работает.
        self._heroes = []
        self._populate_heroes()

    def _on_heroes_finished(self) -> None:
        if self._heroes_worker is not None:
            self._heroes_worker.deleteLater()
            self._heroes_worker = None

    def _populate_heroes(self) -> None:
        flow = self._hero_flow
        if flow is None:
            return
        while flow.count():
            item = flow.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._hero_buttons.clear()

        self._add_hero_chip(flow, "Все герои", 0)
        for hero in self._heroes or []:
            text = (
                f"{hero.name}  {human_count(hero.count)}"
                if hero.count
                else hero.name
            )
            self._add_hero_chip(flow, text, hero.cat_id)
        self._hero_holder.adjustSize()
        self._sync_filter_buttons()

    def _add_hero_chip(self, flow: FlowLayout, text: str, hero_id: int) -> None:
        btn = QPushButton(text)
        btn.setObjectName("chip")
        btn.setCheckable(True)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _=False, h=hero_id: self._set_hero(h))
        flow.addWidget(btn)
        self._hero_buttons[hero_id] = btn

    # -------------------------------------------------------------- поиск
    def _start_search(self) -> None:
        """Ищет по всему каталогу GameBanana (кнопка «Найти» / Enter)."""
        query = self._search.text().strip()
        if len(query) < 2:
            self._error_label.setText("Введите хотя бы 2 символа для поиска.")
            self._error_label.show()
            return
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
        self._total = 0
        self._clear_cards()
        self._scroll.verticalScrollBar().setValue(0)
        self._relayout()
        self._fetch()

    def _run_pending_search(self) -> None:
        query = self._pending_search
        if query is None:
            return
        self._pending_search = None
        if query == self._search.text().strip():
            self._run_search(query)

    def _fetch(self) -> None:
        if self._search_mode:
            self._fetch_search()
            return
        if self._loader is not None and self._loader.isRunning():
            return
        self._set_busy(True)
        self._error_label.hide()
        self._loader = CatalogLoader(
            self._client,
            self._page + 1,
            self._settings.per_page,
            sort=self._sort,
            category_id=self._hero_id or self._category_id,
            parent=self,
        )
        self._loader.got.connect(self._on_loaded)
        self._loader.err.connect(self._on_error)
        self._loader.finished.connect(self._on_loader_finished)
        self._loader.start()

    def _fetch_search(self) -> None:
        if self._search_worker is not None and self._search_worker.isRunning():
            return
        self._set_busy(True)
        self._error_label.hide()
        self._search_worker = SearchLoader(
            self._client,
            self._search_query,
            self._search_page + 1,
            self._settings.per_page,
            parent=self,
        )
        self._search_worker.got.connect(self._on_search_loaded)
        self._search_worker.err.connect(self._on_error)
        self._search_worker.finished.connect(self._on_search_finished)
        self._search_worker.start()

    def _on_search_finished(self) -> None:
        if self._search_worker is not None:
            self._search_worker.deleteLater()
            self._search_worker = None
        if self._pending_refresh:
            self._pending_refresh = False
            QTimer.singleShot(0, self.refresh)
            return
        QTimer.singleShot(0, self._run_pending_search)

    def _on_search_loaded(self, records: list, total: int) -> None:
        self._search_page += 1
        self._total = total
        if not records:
            self._no_more = True
        self._append_records(records)
        self._update_counts()
        self._set_busy(False)
        QTimer.singleShot(0, self._autoload_if_needed)

    def _on_loader_finished(self) -> None:
        if self._loader is not None:
            self._loader.deleteLater()
            self._loader = None
        if self._pending_refresh:
            self._pending_refresh = False
            QTimer.singleShot(0, self.refresh)
            return
        QTimer.singleShot(0, self._run_pending_search)

    def _set_busy(self, busy: bool) -> None:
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

    def _exhausted(self) -> bool:
        """Все доступные записи уже загружены — «Загрузить ещё» не нужен."""
        if self._no_more:
            return True
        return self._total > 0 and len(self._cards) >= self._total

    def _append_records(self, records: list) -> None:
        installed_ids = {
            mod.mod_id for mod in self._mods.list_installed() if mod.mod_id is not None
        }
        known_ids = {card.record.mod_id for card in self._cards}
        for record in records:
            # При пагинации каталог может «сдвинуться» и отдать уже загруженный мод.
            if record.mod_id in known_ids:
                continue
            known_ids.add(record.mod_id)
            card = ModCard(
                record,
                installed=record.mod_id in installed_ids,
                parent=self._grid_holder,
            )
            card.install_requested.connect(self._on_install_clicked)
            self._cards.append(card)
            if record.preview_url:
                self._load_preview(card)
        self._relayout()

    def _on_loaded(self, records: list, next_page: int, total: int) -> None:
        self._page = next_page - 1
        self._total = total
        self._append_records(records)
        self._update_counts()
        self._set_busy(False)
        QTimer.singleShot(0, self._autoload_if_needed)

    def _on_error(self, message: str) -> None:
        self._set_busy(False)
        prefix = "Ошибка поиска" if self._search_mode else "Ошибка загрузки каталога"
        self._error_label.setText(f"{prefix}: {message}")
        self._error_label.show()
        self._count_label.setText("Каталог недоступен — нажмите «Обновить»")

    def _update_counts(self) -> None:
        visible = self._visible_cards()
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
            if not self._category_id and not self._hero_id and self._total:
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
        self._relayout()
        self._update_counts()

    # --------------------------------------------------------------- сетка
    def _visible_cards(self) -> list[ModCard]:
        query = self._search.text().strip().casefold()
        if not query:
            return self._cards
        result = []
        for card in self._cards:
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
        if self._exhausted():
            return
        if self._loader is not None and self._loader.isRunning():
            return
        if self._search_worker is not None and self._search_worker.isRunning():
            return
        bar = self._scroll.verticalScrollBar()
        if bar.maximum() <= 0 or bar.value() >= bar.maximum() - 280:
            self._fetch()

    def eventFilter(self, obj, event):  # noqa: N802 (Qt API)
        if obj is self._scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._schedule_relayout()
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
        self._cards.clear()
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
        for card in self._cards:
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
        for card in self._cards:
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
        if self._mods.is_installed(record.mod_id):
            QMessageBox.information(
                self, "Уже установлено", f"«{record.name}» уже установлен."
            )
            return
        self._request_profile(record, None)

    def _request_profile(self, record: ModRecord, file_id: int | None) -> bool:
        """Запускает загрузку профиля; True — запрос поставлен в очередь."""
        if self._profile_worker is not None and self._profile_worker.isRunning():
            return False
        self._profile_record = record
        self._pending_file_id = file_id
        worker = ApiWorker(self._client.get_mod_profile, record.mod_id, parent=self)
        self._profile_worker = worker
        worker.ok.connect(self._on_profile_loaded)
        worker.err.connect(self._on_profile_error)
        worker.finished.connect(self._on_profile_finished)
        worker.start()
        return True

    def _on_profile_finished(self) -> None:
        if self._profile_worker is not None:
            self._profile_worker.deleteLater()
            self._profile_worker = None
        self._profile_record = None
        self._pending_file_id = None

    def _on_profile_error(self, message: str) -> None:
        QMessageBox.warning(self, "GameBanana", message)

    def _on_profile_loaded(self, profile: dict) -> None:
        record = self._profile_record
        if record is None:
            return
        files: list[ModFile] = profile.get("files") or []
        if not files:
            QMessageBox.information(
                self, "Нет файлов", "У этого мода нет доступных для скачивания файлов."
            )
            return

        target: ModFile | None = None
        if self._pending_file_id is not None:
            # установка по ссылке GameBanana «в 1 клик»: нужен конкретный файл
            wanted = self._pending_file_id
            self._pending_file_id = None
            target = next((f for f in files if f.file_id == wanted), files[0])
        elif len(files) == 1:
            target = files[0]
        else:
            target = self._choose_file(profile.get("name") or record.name, files)
        if target is None:
            return
        self._start_download(record, profile, target)

    def _choose_file(self, mod_name: str, files: list[ModFile]) -> ModFile | None:
        dialog = QDialog(self)
        dialog.setWindowTitle("Выбор файла")
        dialog.setFixedWidth(460)
        layout = QVBoxLayout(dialog)
        title = QLabel(f"Файлы мода «{mod_name}»:")
        title.setObjectName("h2")
        title.setWordWrap(True)
        layout.addWidget(title)

        chosen: list[ModFile | None] = [None]
        for file_item in files:
            caption = f"{file_item.name}  ({human_size(file_item.size)}, скачиваний: {file_item.downloads})"
            btn = QPushButton(caption)
            btn.clicked.connect(
                lambda _=False, f=file_item: (
                    chosen.__setitem__(0, f), dialog.accept()
                )
            )
            layout.addWidget(btn)

        cancel = QPushButton("Отмена")
        cancel.setObjectName("danger")
        cancel.clicked.connect(dialog.reject)
        layout.addWidget(cancel)
        dialog.exec()
        return chosen[0]

    def _start_download(self, record: ModRecord, profile: dict, file_item: ModFile) -> None:
        if self._download_worker is not None and self._download_worker.isRunning():
            return
        name = safe_filename(file_item.name, fallback=f"mod_{file_item.file_id}.vpk")
        dest = app_data_dir() / "downloads" / str(file_item.file_id) / name
        self._download_ctx = (record, profile, file_item)

        dialog = DownloadDialog(self, name)
        self._download_dialog = dialog
        worker = DownloadWorker(
            self._client,
            file_item.download_url,
            dest,
            expected_md5=file_item.md5,
            parent=self,
        )
        self._download_worker = worker
        worker.progress.connect(dialog.on_progress)
        worker.done.connect(self._on_downloaded)
        worker.err.connect(self._on_download_error)
        worker.finished.connect(self._on_download_finished)
        # Кнопка «Отмена» и закрытие окна диалога должны реально остановить
        # загрузку, а не просто перекрасить подпись.
        dialog.cancel_requested.connect(worker.cancel)
        dialog.rejected.connect(worker.cancel)
        worker.start()
        dialog.exec()

    def _on_download_finished(self) -> None:
        if self._download_worker is not None:
            self._download_worker.deleteLater()
            self._download_worker = None
        self._download_ctx = None
        if self._download_dialog is not None:
            self._download_dialog.deleteLater()
            self._download_dialog = None

    def _on_download_error(self, message: str) -> None:
        worker = self._download_worker
        cancelled = bool(worker is not None and worker.was_cancelled)
        if self._download_dialog is not None:
            self._download_dialog.on_error(message, cancelled=cancelled)

    def _on_downloaded(self, path: Path) -> None:
        context = self._download_ctx
        if context is None:
            return
        record, profile, file_item = context
        if self._download_dialog is not None:
            self._download_dialog.accept()

        meta = {
            "mod_id": record.mod_id,
            "mod_name": profile.get("name") or record.name,
            "author": profile.get("author") or record.author,
            "preview_url": profile.get("preview_url") or record.preview_url or "",
            "file_id": file_item.file_id,
            "installed_at": time.strftime("%Y-%m-%d %H:%M"),
        }
        if steam.is_game_running(self._settings.game_process_name):
            QMessageBox.warning(
                self,
                "Deadlock запущен",
                "Игра сейчас запущена. Мод установится, но чтобы он появился "
                "в игре, её нужно перезапустить.",
            )
        try:
            installed = self._mods.install_download(path, meta)
        except ModError as exc:
            QMessageBox.critical(self, "Ошибка установки", str(exc))
            return
        if not installed:
            QMessageBox.warning(
                self, "Установка", "В архиве не нашлось файлов .vpk."
            )
            return

        names = "\n".join(item.file_name for item in installed[:8])
        if len(installed) > 8:
            names += f"\n…и ещё {len(installed) - 8}"
        multi_note = (
            "\n\nМод состоит из нескольких VPK — в «Установленных» он показан "
            "одной строкой и включается/удаляется целиком."
            if len(installed) > 1
            else ""
        )
        # Steam заменяет gameinfo.gi при обновлениях — без строки
        # citadel/addons установленный мод просто не загрузится.
        try:
            fixed = self._mods.ensure_mods_search_path()
        except ModError as exc:
            search_note = f"\n\n⚠ Не удалось включить addons в gameinfo.gi:\n{exc}"
        else:
            search_note = (
                "\n\nВ gameinfo.gi добавлена строка Game citadel/addons."
                if fixed else ""
            )
        QMessageBox.information(
            self,
            "Установка завершена",
            f"Мод установлен ({len(installed)} набор(ов) VPK):\n{names}\n\n"
            f"Папка: {installed[0].path.parent}{multi_note}{search_note}",
        )
        self._mark_installed(record.mod_id)
        self.installed_changed.emit()
        if self._settings.launch_after_install:
            steam.launch_game()

    def _mark_installed(self, mod_id: int | None) -> None:
        for card in self._cards:
            if card.record.mod_id == mod_id:
                card.set_installed(True)

    def sync_installed_state(self) -> None:
        """Обновляет кнопки «Установлен» после изменений на вкладке модов."""
        installed_ids = {
            mod.mod_id for mod in self._mods.list_installed()
            if mod.mod_id is not None
        }
        for card in self._cards:
            card.set_installed(card.record.mod_id in installed_ids)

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

        stub_record = ModRecord(
            mod_id=mod_id, name=f"Мод {mod_id} (ссылка GameBanana)"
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
        if self._download_worker is not None:
            self._download_worker.cancel()
        for worker in (
            self._loader,
            self._search_worker,
            self._profile_worker,
            self._download_worker,
            self._categories_worker,
            self._heroes_worker,
        ):
            if worker is None or not worker.isRunning():
                continue
            worker.wait(5000)
            if worker.isRunning():
                worker.terminate()
                worker.wait(1000)
        self._nam.clearAccessCache()
