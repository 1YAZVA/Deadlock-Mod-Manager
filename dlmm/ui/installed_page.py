# -*- coding: utf-8 -*-
"""Страница «Установленные»: включение/отключение и удаление модов."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkDiskCache, QNetworkRequest
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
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
from dlmm.core.system import open_in_explorer, open_url
from dlmm.ui.theme import DIM, OK
from dlmm.ui.widgets import human_size
from dlmm.ui.workers import ApiWorker

_ROLE_MOD = Qt.ItemDataRole.UserRole
# Категории GameBanana, которые меняют модель героя и чаще всего ломают
# камеру после обновлений игры (Violet и далее).
_CAMERA_CATEGORIES = {"Skins", "Model Replacement"}


class InstalledPage(QWidget):
    """Список .vpk в game/citadel/addons с действиями."""

    changed = pyqtSignal()  # моды включили/отключили/удалили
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
        self._icon_size = QSize(56, 34)
        self._icon_items: dict[str, QTableWidgetItem] = {}
        self._pixmaps: dict[str, QPixmap] = {}
        self._placeholders: dict[str, QPixmap] = {}
        self._resolved: dict[str, str] = {}
        self._loading_urls: set[str] = set()
        self._profile_queue: list[InstalledMod] = []
        self._profile_pending: set[str] = set()
        self._profile_failed: set[str] = set()
        self._profile_workers: set[ApiWorker] = set()
        self._profile_active = 0
        self._populating = False

        self._nam = QNetworkAccessManager(self)
        cache = QNetworkDiskCache(self)
        cache_dir = app_data_dir() / "cache" / "previews"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.setCacheDirectory(str(cache_dir))
        cache.setMaximumCacheSize(128 * 1024 * 1024)
        self._nam.setCache(cache)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(10)

        head = QHBoxLayout()
        title = QLabel("Установленные моды")
        title.setObjectName("h2")
        self._count_label = QLabel()
        self._count_label.setObjectName("dim")
        head.addWidget(title)
        head.addSpacing(10)
        head.addWidget(self._count_label)
        head.addStretch(1)
        self._share_btn = QPushButton("Поделиться сборкой")
        self._share_btn.setObjectName("gold")
        self._share_btn.setToolTip(
            "Скопировать список установленных модов — другом сможет "
            "вставить его в «Импорт сборки» и скачать всё сразу."
        )
        self._share_btn.clicked.connect(self._share_collection)
        self._import_btn = QPushButton("Импорт сборки")
        self._import_btn.setToolTip(
            "Вставить сборку, присланную другим игроком, и установить "
            "все моды по очереди."
        )
        self._import_btn.clicked.connect(lambda: self.import_requested.emit(""))
        refresh_btn = QPushButton("Обновить")
        refresh_btn.clicked.connect(self.refresh)
        head.addWidget(self._share_btn)
        head.addWidget(self._import_btn)
        head.addWidget(refresh_btn)
        root.addLayout(head)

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
        fix_btn.clicked.connect(self._fix_search_path)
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
            "Установлены моды моделей/скинов. Если камера в игре застряла "
            "после обновления Deadlock — отключите такие моды."
        )
        self._camera_label.setObjectName("warn")
        self._camera_label.setWordWrap(True)
        camera_btn = QPushButton("Камера сломалась?")
        camera_btn.setObjectName("gold")
        camera_btn.clicked.connect(self._show_camera_help)
        camera_layout.addWidget(self._camera_label, 1)
        camera_layout.addWidget(camera_btn)
        self._camera_bar.setVisible(False)
        root.addWidget(self._camera_bar)

        toolbar = QHBoxLayout()
        self._toggle_btn = QPushButton("Отключить")
        self._toggle_btn.setEnabled(False)
        self._toggle_btn.clicked.connect(self._toggle_selected)
        self._delete_btn = QPushButton("Удалить")
        self._delete_btn.setObjectName("danger")
        self._delete_btn.setEnabled(False)
        self._delete_btn.clicked.connect(self._delete_selected)
        self._folder_btn = QPushButton("Открыть папку модов")
        self._folder_btn.clicked.connect(self._open_folder)
        self._repair_btn = QPushButton("Починить названия")
        self._repair_btn.setToolTip(
            "Игра читает только pak01_dir.vpk … pak99_dir.vpk. "
            "Кнопка переименует остальные файлы в правильные имена."
        )
        self._repair_btn.clicked.connect(self._repair_names)
        self._camera_help_btn = QPushButton("Камера сломалась?")
        self._camera_help_btn.setToolTip(
            "Что делать, если после обновления Deadlock камера застряла "
            "в герое: безопасный режим, поиск виновника, Camera Fixer."
        )
        self._camera_help_btn.clicked.connect(self._show_camera_help)
        self._safe_btn = QPushButton("Отключить все")
        self._safe_btn.setObjectName("gold")
        self._safe_btn.setToolTip(
            "Безопасный режим: отключить все моды одним кликом. Если камера "
            "перестала ломаться — включайте моды по одному и найдите виновника."
        )
        self._safe_btn.clicked.connect(self._toggle_all)
        toolbar.addWidget(self._toggle_btn)
        toolbar.addWidget(self._delete_btn)
        toolbar.addWidget(self._safe_btn)
        toolbar.addWidget(self._camera_help_btn)
        toolbar.addWidget(self._folder_btn)
        toolbar.addWidget(self._repair_btn)
        toolbar.addStretch(1)
        root.addLayout(toolbar)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Мод", "Автор", "Размер", "Статус"])
        self._table.verticalHeader().setVisible(False)
        self._table.setIconSize(self._icon_size)
        self._table.verticalHeader().setDefaultSectionSize(54)
        self._table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(False)
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._table.itemSelectionChanged.connect(self._update_buttons)
        self._table.itemChanged.connect(self._on_item_changed)
        root.addWidget(self._table, 1)

        self._hint_label = QLabel()
        self._hint_label.setObjectName("dim")
        self._hint_label.setWordWrap(True)
        root.addWidget(self._hint_label)

    # ------------------------------------------------------------ данные
    def refresh(self) -> None:
        mods = self._mods.list_installed()
        self._populating = True
        self._table.setRowCount(len(mods))
        self._icon_items.clear()
        for row, mod in enumerate(mods):
            name_item = QTableWidgetItem(mod.mod_name or mod.file_name)
            name_item.setData(_ROLE_MOD, mod)
            files = mod.file_names or [mod.file_name]
            name_item.setToolTip(
                "Файлы: " + ", ".join(files)
                if len(files) > 1
                else f"Файл: {mod.file_name}"
            )
            if mod.category:
                name_item.setToolTip(
                    f"{name_item.toolTip()}\nКатегория: {mod.category}"
                )
            self._table.setItem(row, 0, name_item)
            self._icon_items[mod.file_name] = name_item
            self._apply_row_icon(mod, name_item)
            self._table.setItem(row, 1, QTableWidgetItem(mod.author or "—"))
            self._table.setItem(row, 2, QTableWidgetItem(human_size(mod.size)))
            status = "Включён" if mod.enabled else "Отключён"
            if len(files) > 1:
                status += f" · файлов: {len(files)}"
            status_item = QTableWidgetItem(status)
            status_item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsUserCheckable
            )
            status_item.setCheckState(
                Qt.CheckState.Checked if mod.enabled else Qt.CheckState.Unchecked
            )
            status_item.setToolTip(
                "Галочка включает и отключает мод (файл переименовывается "
                "в .vpk.off). Можно пользоваться и кнопкой сверху."
            )
            status_item.setForeground(
                QColor(OK if mod.enabled else DIM)
            )
            self._table.setItem(row, 3, status_item)
        self._populating = False

        self._count_label.setText(f"Модов: {len(mods)}")
        any_enabled = any(mod.enabled for mod in mods)
        self._safe_btn.setText("Отключить все" if any_enabled else "Включить все")
        self._safe_btn.setEnabled(bool(mods))
        camera_risk = any(
            mod.model.casefold() == "mod"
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
        if not self._settings.game_path:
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
                "«Починить названия»."
            )
        elif not mods:
            self._hint_label.setText(
                "Моды не установлены. Откройте «Каталог модов» и нажмите "
                "«Установить» на любой карточке."
            )
        else:
            self._hint_label.setText(
                "Файлы лежат в game/citadel/addons и называются pakNN_dir.vpk. "
                "«Отключён» = переименован в .vpk.off и не загружается игрой. "
                "Мод из нескольких VPK показан одной строкой."
            )
        self._update_buttons()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        """Галочка в колонке «Статус» включает/отключает весь мод."""
        if self._populating or item.column() != 3:
            return
        name_item = self._table.item(item.row(), 0)
        if name_item is None:
            return
        mod = name_item.data(_ROLE_MOD)
        if not isinstance(mod, InstalledMod):
            return
        enabled = item.checkState() == Qt.CheckState.Checked
        if enabled == mod.enabled:
            return
        # Перестраивать таблицу прямо из обработчика itemChanged нельзя —
        # откладываем до возврата в цикл событий.
        QTimer.singleShot(0, lambda m=mod, on=enabled: self._apply_row_enabled(m, on))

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
            if mod.enabled == enabled:
                continue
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
            "2. Включайте моды по одному галочкой в колонке «Статус» "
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
    def _apply_row_icon(self, mod: InstalledMod, item: QTableWidgetItem) -> None:
        key = mod.file_name
        url = mod.preview_url or self._resolved.get(key, "")
        if url:
            self._resolved[key] = url
            pixmap = self._pixmaps.get(url)
            if pixmap is not None:
                item.setIcon(QIcon(pixmap))
                return
            item.setIcon(QIcon(self._placeholder_icon(mod)))
            self._load_icon(url, key)
            return

        item.setIcon(QIcon(self._placeholder_icon(mod)))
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
        font.setPointSize(15)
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
        icon = QIcon(scaled)
        for name, item in self._icon_items.items():
            if self._resolved.get(name) == url:
                item.setIcon(icon)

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
                item.setIcon(QIcon(pixmap))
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

    def _selected(self) -> InstalledMod | None:
        rows = self._table.selectionModel().selectedRows() if self._table.selectionModel() else []
        if not rows:
            return None
        item = self._table.item(rows[0].row(), 0)
        return item.data(_ROLE_MOD) if item else None

    def _update_buttons(self) -> None:
        mod = self._selected()
        has = mod is not None
        self._toggle_btn.setEnabled(has)
        self._delete_btn.setEnabled(has)
        if has:
            self._toggle_btn.setText("Отключить" if mod.enabled else "Включить")

    # ------------------------------------------------------------ действия
    def _toggle_selected(self) -> None:
        mod = self._selected()
        if mod is None:
            return
        enabled = not mod.enabled
        try:
            for name in mod.file_names or [mod.file_name]:
                self._mods.set_enabled(name, enabled)
        except ModError as exc:
            QMessageBox.warning(self, "Не удалось переключить мод", str(exc))
        self.refresh()
        self.changed.emit()

    def _delete_selected(self) -> None:
        mod = self._selected()
        if mod is None:
            return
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

    def _repair_names(self) -> None:
        """Переименовывает файлы модов в pakNN_dir.vpk, которые читает игра."""
        try:
            renamed = self._mods.normalize_slots()
        except ModError as exc:
            QMessageBox.warning(self, "Не удалось переименовать", str(exc))
            return
        if renamed:
            lines = "\n".join(f"• {old} → {new}" for old, new in renamed[:12])
            if len(renamed) > 12:
                lines += f"\n…и ещё {len(renamed) - 12}"
            QMessageBox.information(
                self,
                "Готово",
                "Файлы переименованы в формат, который читает игра "
                "(pakNN_dir.vpk):\n\n" + lines,
            )
        else:
            QMessageBox.information(
                self,
                "Готово",
                "Все моды уже названы правильно (pakNN_dir.vpk).",
            )
        self.refresh()
        self.changed.emit()

    def _fix_search_path(self) -> None:
        """Дописывает citadel/addons в gameinfo.gi по кнопке."""
        try:
            changed = self._mods.ensure_mods_search_path()
        except ModError as exc:
            QMessageBox.warning(self, "gameinfo.gi", str(exc))
            return
        if changed:
            QMessageBox.information(
                self,
                "Готово",
                "В gameinfo.gi добавлена строка Game citadel/addons.\n"
                "Теперь игра будет загружать моды из папки addons.",
            )
        else:
            QMessageBox.information(
                self, "Готово", "Загрузка папки addons уже включена."
            )
        self.refresh()

    def _open_folder(self) -> None:
        addons = self._mods.addons_dir
        if addons is not None and addons.parent.exists():
            open_in_explorer(addons if addons.exists() else addons.parent)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        self.refresh()
