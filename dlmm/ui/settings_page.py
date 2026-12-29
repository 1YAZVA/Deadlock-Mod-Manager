# -*- coding: utf-8 -*-
"""Страница «Настройки»: путь к игре, API/зеркало, поведение приложения."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QScrollArea,
    QSizePolicy,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from dlmm.api.gamebanana import GameBananaClient
from dlmm.config import DEFAULT_PROCESS_NAME, app_data_dir
from dlmm.core import steam
from dlmm.core.mods import ModError
from dlmm.core.system import (
    is_protocol_handler_registered,
    is_windows,
    open_in_explorer,
    set_autostart,
    set_protocol_handler,
)
from dlmm.ui.workers import ApiWorker


class SettingsPage(QWidget):
    """Форма настроек; по кнопке «Сохранить» — сигнал saved."""

    saved = pyqtSignal()
    repair_requested = pyqtSignal()
    update_requested = pyqtSignal()

    def __init__(self, settings, client, mods, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._client = client
        self._mods = mods
        self._api_worker: ApiWorker | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(12)

        title = QLabel("Настройки")
        title.setObjectName("h2")
        root.addWidget(title)
        caption = QLabel("Путь к игре, запуск и управление приложением.")
        caption.setObjectName("dim")
        root.addWidget(caption)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        sections = QVBoxLayout(host)
        sections.setContentsMargins(0, 0, 8, 0)
        sections.setSpacing(12)
        scroll.setWidget(host)
        root.addWidget(scroll, 1)

        def section(name: str, description: str) -> QFormLayout:
            panel = QFrame()
            panel.setObjectName("panel")
            panel_layout = QVBoxLayout(panel)
            panel_layout.setContentsMargins(14, 14, 14, 14)
            header = QLabel(name)
            header.setObjectName("h2")
            panel_layout.addWidget(header)
            hint = QLabel(description)
            hint.setObjectName("dim")
            hint.setWordWrap(True)
            panel_layout.addWidget(hint)
            form = QFormLayout()
            form.setSpacing(10)
            form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
            panel_layout.addLayout(form)
            sections.addWidget(panel)
            return form

        form = section("Deadlock и моды", "Менеджер сам ищет игру в библиотеках Steam и создаёт папку addons.")

        # --- путь к игре
        game_path_row = QHBoxLayout()
        self._game_path_edit = QLineEdit(settings.game_path)
        self._game_path_edit.setMinimumWidth(80)
        self._game_path_edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._game_path_edit.setPlaceholderText(r"C:\Program Files (x86)\Steam\steamapps\common\Deadlock")
        browse_btn = QPushButton("Обзор…")
        browse_btn.clicked.connect(self._browse_game_path)
        detect_btn = QPushButton("Найти игру")
        detect_btn.setToolTip("Найти автоматически во всех библиотеках Steam")
        detect_btn.clicked.connect(self._auto_detect)
        game_path_row.addWidget(self._game_path_edit, 1)
        game_path_row.addWidget(browse_btn)
        game_path_row.addWidget(detect_btn)
        form.addRow("Папка Deadlock:", game_path_row)
        self._path_status = QLabel()
        self._path_status.setObjectName("dim")
        self._path_status.setWordWrap(True)
        self._game_path_edit.textChanged.connect(self._show_path_status)
        form.addRow(self._path_status)
        repair_row = QHBoxLayout()
        repair_btn = QPushButton("Починить моды")
        repair_btn.setObjectName("gold")
        repair_btn.clicked.connect(self._repair)
        folder_btn = QPushButton("Открыть папку модов")
        folder_btn.clicked.connect(self._open_mod_folder)
        repair_row.addWidget(repair_btn)
        repair_row.addWidget(folder_btn)
        repair_row.addStretch(1)
        form.addRow(repair_row)

        self._process_edit = QLineEdit(settings.game_process_name)
        self._process_edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._process_edit.setToolTip(
            "Имя процесса игры для отслеживания Vanilla-сессии (по умолчанию citadel.exe)"
        )
        form.addRow("Процесс игры:", self._process_edit)

        # --- GameBanana
        form = section("Каталог модов", "Источник файлов GameBanana. Обычно менять адреса не требуется.")
        self._api_edit = QLineEdit(settings.api_base_url)
        form.addRow("GameBanana API:", self._api_edit)
        self._mirror_edit = QLineEdit(settings.download_mirror)
        self._mirror_edit.setPlaceholderText("пусто = официальный сервер gamebanana.com")
        form.addRow("Зеркало загрузок:", self._mirror_edit)
        self._per_page_spin = QSpinBox()
        self._per_page_spin.setRange(1, 48)
        self._per_page_spin.setValue(settings.per_page)
        self._per_page_spin.setToolTip("Количество модов при следующей загрузке страницы каталога.")
        form.addRow("Модов на странице:", self._per_page_spin)
        check_btn = QPushButton("Проверить GameBanana")
        check_btn.clicked.connect(self._check_api)
        form.addRow(check_btn)

        # --- поведение
        form = section("Поведение приложения", "Выберите, как менеджер должен запускаться и работать в фоне.")
        self._tray_check = QCheckBox("Сворачивать в трей при закрытии окна")
        self._tray_check.setChecked(settings.minimize_to_tray)
        self._autostart_check = QCheckBox("Автозапуск с Windows")
        self._autostart_check.setChecked(settings.autostart)
        self._launch_check = QCheckBox("Запускать игру после установки мода")
        self._launch_check.setChecked(settings.launch_after_install)
        self._updates_check = QCheckBox("Проверять обновления при запуске")
        self._updates_check.setChecked(settings.check_updates)
        self._updates_check.setToolTip(
            "При выходе новой версии вверху приложения появится кнопка "
            "«Обновить» — она скачает и установит обновление сама"
        )
        self._protocol_check = QCheckBox(
            "Установка в один клик с GameBanana"
        )
        self._protocol_check.setToolTip("Открывать ссылки deadlock-mod-manager:// из GameBanana в этом менеджере.")
        self._protocol_initial = is_protocol_handler_registered()
        self._protocol_check.setChecked(self._protocol_initial)
        if not is_windows():
            self._protocol_check.setEnabled(False)
            self._protocol_check.setToolTip(
                "Регистрация протокола доступна только в Windows"
            )
        form.addRow(self._tray_check)
        form.addRow(self._autostart_check)
        form.addRow(self._launch_check)
        form.addRow(self._updates_check)
        form.addRow(self._protocol_check)

        self._timeout_spin = QSpinBox()
        self._timeout_spin.setRange(30, 3600)
        self._timeout_spin.setValue(int(settings.vanilla_watch_timeout))
        self._timeout_spin.setSuffix(" сек")
        self._timeout_spin.setToolTip(
            "Сколько секунд после запуска Vanilla ждать появления процесса игры, "
            "прежде чем вернуть моды"
        )
        form.addRow("Ожидать запуск без модов:", self._timeout_spin)
        update_btn = QPushButton("Проверить обновления менеджера")
        update_btn.clicked.connect(self.update_requested.emit)
        form.addRow(update_btn)

        form = section("Данные и диагностика", "Настройки и список модов сохраняются отдельно от приложения.")
        data_btn = QPushButton("Открыть папку данных")
        data_btn.clicked.connect(lambda: open_in_explorer(app_data_dir()))
        form.addRow(data_btn)
        hint = QLabel(f"Данные: {app_data_dir()} (config.json, installed.json, dlmm.log)")
        hint.setObjectName("dim")
        hint.setWordWrap(True)
        form.addRow(hint)
        sections.addStretch(1)

        # --- кнопки
        buttons = QHBoxLayout()
        save_btn = QPushButton("Сохранить настройки")
        save_btn.setObjectName("primary")
        save_btn.clicked.connect(self._save)
        buttons.addWidget(save_btn)
        buttons.addStretch(1)
        root.addLayout(buttons)

        self._status = QLabel()
        self._status.setObjectName("dim")
        self._status.setWordWrap(True)
        root.addWidget(self._status)

        # Длинный путь не должен выглядеть обрезанным слева при старте.
        self._game_path_edit.setCursorPosition(0)
        self._show_path_status()

    def _show_path_status(self, *_args) -> None:
        selected = steam.normalize_game_dir(self._game_path_edit.text().strip())
        if selected is None:
            self._path_status.setText("Папка игры пока не найдена. Нажмите «Найти игру» или «Обзор…».")
        else:
            addons = selected / "game" / "citadel" / "addons"
            status = "найдена" if addons.is_dir() else "будет создана"
            self._path_status.setText(f"Папка модов {status}: {addons}")

    def _repair(self) -> None:
        # Не менять сохранённую библиотеку по несохранённому полю.
        if self._game_path_edit.text().strip() != self._settings.game_path:
            QMessageBox.information(self, "Настройки", "Сначала сохраните выбранную папку игры.")
            return
        self.repair_requested.emit()

    def _open_mod_folder(self) -> None:
        if self._game_path_edit.text().strip() != self._settings.game_path:
            QMessageBox.information(self, "Настройки", "Сначала сохраните выбранную папку игры.")
            return
        try:
            self._mods.prepare_game_folder()
        except ModError as exc:
            QMessageBox.warning(self, "Папка модов", str(exc))
            return
        folder = self._mods.addons_dir
        if folder is None or not folder.is_dir():
            QMessageBox.information(self, "Папка модов", "Моды временно отключены. Закройте игру и восстановите их.")
            return
        open_in_explorer(folder)
        self.sync_from_settings()

    # -------------------------------------------------------------- helpers
    def _browse_game_path(self) -> None:
        current = self._game_path_edit.text().strip()
        start = current if current and Path(current).exists() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(
            self, "Выберите папку игры (steamapps/common/Deadlock)", start
        )
        if chosen:
            self._game_path_edit.setText(chosen)

    def _auto_detect(self) -> None:
        found = steam.find_game_dir()
        if found is None:
            QMessageBox.warning(
                self,
                "Steam не найден",
                "Не удалось определить путь автоматически.\n"
                "Проверьте, что Steam установлен, и укажите путь вручную.",
            )
            return
        self._game_path_edit.setText(str(found))
        self._status.setText(f"Игра найдена: {found}")

    def _check_api(self) -> None:
        if self._api_worker is not None and self._api_worker.isRunning():
            return
        self._status.setText("Проверка API…")
        base = self._api_edit.text().strip() or "https://gamebanana.com/apiv11"
        mirror = self._mirror_edit.text().strip()
        client = GameBananaClient(base, mirror)
        # Проверяем именно то, что введено в поле, не меняя рабочий клиент.
        self._api_worker = ApiWorker(client.get_feed_page, 1, parent=self)
        self._api_worker.ok.connect(self._api_ok)
        self._api_worker.err.connect(self._api_err)
        self._api_worker.finished.connect(self._api_finished)
        self._api_worker.start()

    def _api_finished(self) -> None:
        if self._api_worker is not None:
            self._api_worker.deleteLater()
            self._api_worker = None

    def _api_ok(self, result) -> None:
        records, _total = result
        names = ", ".join(rec.name for rec in records[:3]) or "—"
        self._status.setText(f"API работает. Свежие моды: {names}…")

    def _api_err(self, message: str) -> None:
        self._status.setText(f"Ошибка API: {message}")

    def shutdown(self) -> None:
        """Останавливает проверку API при выходе из приложения."""
        worker = self._api_worker
        if worker is not None and worker.isRunning():
            worker.wait(3000)
            if worker.isRunning():
                worker.terminate()
                worker.wait(1000)

    # -------------------------------------------------------------- save
    def sync_from_settings(self) -> None:
        """Обновляет поля формы из текущего объекта настроек (после автоопределения пути)."""
        s = self._settings
        self._game_path_edit.setText(s.game_path)
        self._game_path_edit.setCursorPosition(0)
        self._process_edit.setText(s.game_process_name)
        self._api_edit.setText(s.api_base_url)
        self._mirror_edit.setText(s.download_mirror)
        self._tray_check.setChecked(s.minimize_to_tray)
        self._autostart_check.setChecked(s.autostart)
        self._launch_check.setChecked(s.launch_after_install)
        self._updates_check.setChecked(s.check_updates)
        self._timeout_spin.setValue(int(s.vanilla_watch_timeout))
        self._per_page_spin.setValue(s.per_page)
        self._show_path_status()
        self._protocol_initial = is_protocol_handler_registered()
        self._protocol_check.setChecked(self._protocol_initial)

    def _save(self) -> None:
        s = self._settings
        game_path = self._game_path_edit.text().strip()
        if game_path != s.game_path and (self._mods.is_vanilla_active() or steam.is_game_running(s.game_process_name)):
            QMessageBox.warning(self, "Папка Deadlock", "Закройте игру и восстановите временно отключённые моды, прежде чем менять папку.")
            return
        if game_path:
            # «Обзор…» может вернуть addons или game/citadel — сохраняем корень.
            resolved = steam.normalize_game_dir(game_path)
            if resolved is not None:
                game_path = str(resolved)
                self._game_path_edit.setText(game_path)
            else:
                QMessageBox.warning(self, "Папка Deadlock", "Нужна настоящая папка игры с game/citadel. Укажите её вручную или найдите автоматически.")
                return

        s.game_path = game_path
        s.game_process_name = self._process_edit.text().strip() or DEFAULT_PROCESS_NAME
        s.api_base_url = self._api_edit.text().strip() or "https://gamebanana.com/apiv11"
        s.download_mirror = self._mirror_edit.text().strip()
        s.minimize_to_tray = self._tray_check.isChecked()
        s.autostart = self._autostart_check.isChecked()
        s.launch_after_install = self._launch_check.isChecked()
        s.check_updates = self._updates_check.isChecked()
        s.vanilla_watch_timeout = self._timeout_spin.value()
        s.per_page = self._per_page_spin.value()

        protocol_enabled = self._protocol_check.isChecked()
        try:
            set_autostart(s.autostart)
            # Не трогаем реестр, если галочка не менялась: иначе сохранение
            # любых настроек снимало бы регистрацию протокола.
            if protocol_enabled != self._protocol_initial:
                set_protocol_handler(protocol_enabled)
                self._protocol_initial = is_protocol_handler_registered()
        except OSError as exc:
            QMessageBox.warning(
                self, "Реестр Windows", f"Не удалось обновить настройки системы: {exc}"
            )
        s.save()
        if game_path:
            try:
                self._mods.prepare_game_folder()
            except ModError as exc:
                self._status.setText(f"Не удалось подготовить папку модов: {exc}")
        self._show_path_status()
        self.saved.emit()
        QMessageBox.information(self, "Настройки", "Настройки сохранены.")
