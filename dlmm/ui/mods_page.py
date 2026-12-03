# -*- coding: utf-8 -*-
"""Страница каталога модов: лента GameBanana, поиск, установка."""
from __future__ import annotations

import time
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkDiskCache,
    QNetworkReply,
    QNetworkRequest,
)
from PyQt6.QtWidgets import (
    QDialog,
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
    ModFile,
    ModRecord,
    parse_mmdl_url,
    safe_filename,
)
from dlmm.config import app_data_dir
from dlmm.core import steam
from dlmm.core.mods import ModError
from dlmm.ui.widgets import DownloadDialog, ModCard, human_size
from dlmm.ui.workers import ApiWorker, CatalogLoader, DownloadWorker, SearchLoader


class ModsPage(QWidget):
    """Каталог модов Deadlock с GameBanana (Game ID 20948)."""

    installed_changed = pyqtSignal()

    def __init__(self, settings, client, mods, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._client = client
        self._mods = mods

        self._cards: list[ModCard] = []
        self._page = 0            # последняя загруженная страница ленты
        self._total = 0
        self._loader: CatalogLoader | None = None
        self._search_worker: SearchLoader | None = None
        self._search_mode = False
        self._search_query = ""
        self._search_page = 0
        self._pending_search: str | None = None
        self._no_more = False
        self._profile_worker: ApiWorker | None = None
        self._profile_record: ModRecord | None = None
        self._download_worker: DownloadWorker | None = None
        self._download_dialog: DownloadDialog | None = None
        self._download_ctx: tuple[ModRecord, dict, ModFile] | None = None
        self._pending_file_id: int | None = None  # для установки по ссылке 1-клик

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
        subtitle = QLabel("GameBanana · Deadlock (Game ID 20948)")
        subtitle.setObjectName("dim")
        titles.addWidget(title)
        titles.addWidget(subtitle)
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
            "Поиск: Enter — по всему каталогу, ввод — фильтр загруженных…"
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

        # --- сетка карточек
        self._grid_holder = QWidget()
        self._grid = QGridLayout(self._grid_holder)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(14)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._grid_holder)
        root.addWidget(scroll, 1)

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

        # первая загрузка — чуть позже показа окна, чтобы UI отрисовался
        QTimer.singleShot(150, self.refresh)

    # ------------------------------------------------------------- каталог
    def refresh(self) -> None:
        """Сбрасывает каталог и грузит первую страницу ленты."""
        if self._loader is not None and self._loader.isRunning():
            return
        if self._search_worker is not None and self._search_worker.isRunning():
            return
        self._pending_search = None
        self._search_mode = False
        self._search_query = ""
        self._search_page = 0
        self._no_more = False
        self._cards.clear()
        self._page = 0
        self._total = 0
        self._relayout()
        self._fetch()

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
        self._error_label.hide()
        self._search_mode = True
        self._search_query = query
        self._search_page = 0
        self._no_more = False
        self._total = 0
        self._cards.clear()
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
            self._client, self._page + 1, self._settings.per_page, parent=self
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
        QTimer.singleShot(0, self._run_pending_search)

    def _on_search_loaded(self, records: list, total: int) -> None:
        self._search_page += 1
        self._total = total
        if not records:
            self._no_more = True
        self._append_records(records)
        self._update_counts()
        self._set_busy(False)

    def _on_loader_finished(self) -> None:
        if self._loader is not None:
            self._loader.deleteLater()
            self._loader = None
        QTimer.singleShot(0, self._run_pending_search)

    def _set_busy(self, busy: bool) -> None:
        self._refresh_btn.setEnabled(not busy)
        self._more_btn.setEnabled(not busy and not self._exhausted())
        self._search_btn.setEnabled(not busy)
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
            # При пагинации лента может «сдвинуться» и отдать уже загруженный мод.
            if record.mod_id in known_ids:
                continue
            known_ids.add(record.mod_id)
            card = ModCard(record, installed=record.mod_id in installed_ids)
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
                f"Найдено: {len(visible)} из загруженных {len(self._cards)}"
            )
        else:
            self._count_label.setText(
                f"Показано: {len(self._cards)} из ~{self._total} записей Deadlock"
            )

    def _on_search_changed(self) -> None:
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
        width = self._grid_holder.width() or max(0, self.width() - 40)
        return max(1, int(width) // (ModCard.CARD_W + 14))

    def _relayout(self) -> None:
        grid = self._grid
        while grid.count():
            item = grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
        for r in range(grid.rowCount()):
            grid.setRowStretch(r, 0)
        for c in range(grid.columnCount()):
            grid.setColumnStretch(c, 0)

        cards = self._visible_cards()
        cols = self._columns()
        for i, card in enumerate(cards):
            card.show()
            grid.addWidget(
                card,
                i // cols,
                i % cols,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            )
        rows = (len(cards) + cols - 1) // cols
        grid.setColumnStretch(cols, 1)
        grid.setRowStretch(rows, 1)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._relayout()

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
            card.set_preview(pixmap)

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
            "file_id": file_item.file_id,
            "installed_at": time.strftime("%Y-%m-%d %H:%M"),
        }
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
            f"Мод установлен ({len(installed)} файл(ов)):\n{names}\n\n"
            f"Папка: {installed[0].path.parent}{search_note}",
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
        ):
            if worker is None or not worker.isRunning():
                continue
            worker.wait(5000)
            if worker.isRunning():
                worker.terminate()
                worker.wait(1000)
        self._nam.clearAccessCache()
