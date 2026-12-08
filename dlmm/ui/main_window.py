# -*- coding: utf-8 -*-
"""Главное окно: боковая панель, навигация, кнопки запуска игры, Vanilla-логика."""
from __future__ import annotations

import logging
from pathlib import Path

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from dlmm import __version__
from dlmm.api.gamebanana import parse_mmdl_url
from dlmm.config import Settings
from dlmm.core import steam
from dlmm.core.collection import parse_collection_link
from dlmm.core.mods import ModError, ModManager
from dlmm.core.updater import (
    UpdateError,
    UpdateInfo,
    check_for_update,
    launch_installer_and_restart,
)
from dlmm.paths import asset
from dlmm.ui.downloads_panel import DownloadsPanel
from dlmm.ui.installed_page import InstalledPage
from dlmm.ui.mods_page import ModsPage
from dlmm.ui.settings_page import SettingsPage
from dlmm.ui.theme import ACCENT, gold_glow
from dlmm.ui.update_banner import UpdateBanner
from dlmm.ui.workers import ApiWorker, GameSessionWatcher

logger = logging.getLogger("dlmm")


def _default_logo(size: int = 44) -> QPixmap:
    """Рисует логотип «прицел», если assets/logo.png ещё не сгенерирован.

    Набор иконок создаётся tools/make_icons.py при сборке и не хранится в
    репозитории, поэтому запуск из исходников раньше показывал «квадратик»
    вместо логотипа (символ ◉ отсутствует в некоторых шрифтах).
    """
    ratio = 2
    pixmap = QPixmap(size * ratio, size * ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    pixmap.setDevicePixelRatio(ratio)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(ACCENT))
        pen.setWidthF(2.0)
        painter.setPen(pen)
        margin = 4.0
        painter.drawEllipse(
            QRectF(margin, margin, size - margin * 2, size - margin * 2)
        )
        center = size / 2
        gap = 6.0
        painter.drawLine(QPointF(center, 1), QPointF(center, center - gap))
        painter.drawLine(QPointF(center, center + gap), QPointF(center, size - 1))
        painter.drawLine(QPointF(1, center), QPointF(center - gap, center))
        painter.drawLine(QPointF(center + gap, center), QPointF(size - 1, center))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(ACCENT))
        painter.drawEllipse(QPointF(center, center), 2.4, 2.4)
    finally:
        painter.end()
    return pixmap


class MainWindow(QMainWindow):
    """Окно приложения: сайдбар с логотипом и страницами + кнопки запуска."""

    def __init__(self, settings: Settings, client, mods: ModManager) -> None:
        super().__init__()
        self._settings = settings
        self._client = client
        self._mods = mods
        self._tray = None
        self._force_quit = False
        self._tray_hint_shown = False
        self._vanilla_watcher: GameSessionWatcher | None = None
        self._update_check_worker: ApiWorker | None = None
        self._update_info: UpdateInfo | None = None

        self.setWindowTitle("Deadlock Mod Manager")
        self.resize(*settings.window_size)
        icon = asset("icon.png")
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        else:
            self.setWindowIcon(QIcon(_default_logo(64)))

        central = QWidget()
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._build_sidebar())

        self._stack = QStackedWidget()
        self._mods_page = ModsPage(settings, client, mods)
        self._installed_page = InstalledPage(settings, mods, client)
        self._settings_page = SettingsPage(settings, client, mods)
        self._downloads_panel = DownloadsPanel()
        self._mods_page.set_downloads_panel(self._downloads_panel)
        self._mods_page.installed_changed.connect(self._installed_page.refresh)
        self._installed_page.changed.connect(self._mods_page.sync_installed_state)
        self._installed_page.import_requested.connect(self._open_collection_import)
        self._settings_page.saved.connect(self._on_settings_saved)
        self._stack.addWidget(self._mods_page)
        self._stack.addWidget(self._installed_page)
        self._stack.addWidget(self._settings_page)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self._update_banner = UpdateBanner()
        self._update_banner.install_ready.connect(self._install_update)
        content_layout.addWidget(self._update_banner)
        content_layout.addWidget(self._stack, 1)
        # Панель загрузок внизу окна (как в Steam): видна, пока идёт
        # скачивание, и не перекрывает каталог отдельным окном.
        content_layout.addWidget(self._downloads_panel)
        layout.addWidget(content, 1)
        self.setCentralWidget(central)

        self._update_status()
        self._switch_page(0)
        # Проверка обновлений не должна задерживать первый показ каталога.
        QTimer.singleShot(2500, self._check_updates)

    def _update_status(self) -> None:
        """Постоянная строка состояния: где лежат моды и источники данных."""
        raw = (self._settings.game_path or "").strip()
        resolved = steam.normalize_game_dir(raw) if raw else None
        if resolved is not None:
            where = f"Моды: {resolved / 'game' / 'citadel' / 'addons'}"
        elif raw:
            where = f"Моды: {raw}/game/citadel/addons"
        else:
            where = "Путь к игре не задан — откройте «Настройки»"
        self.statusBar().showMessage(
            f"{where} · Steam AppID 1422450 · GameBanana 20948"
        )

    def _flash_status(self, text: str, ms: int = 5000) -> None:
        """Временное сообщение, после которого возвращается путь к модам."""
        self.statusBar().showMessage(text, ms)
        QTimer.singleShot(ms + 150, self._restore_status)

    def _restore_status(self) -> None:
        # Не затираем более новое сообщение, показанное после нас.
        if not self.statusBar().currentMessage():
            self._update_status()

    # ------------------------------------------------------------ обновления
    def _check_updates(self) -> None:
        """Фоновая проверка GitHub Releases (не блокирует интерфейс)."""
        if self._force_quit or not self._settings.check_updates:
            return
        if self._update_check_worker is not None and self._update_check_worker.isRunning():
            return
        worker = ApiWorker(check_for_update, __version__, parent=self)
        self._update_check_worker = worker
        worker.ok.connect(self._on_update_checked)
        worker.err.connect(self._on_update_error)
        worker.finished.connect(self._on_update_check_finished)
        worker.start()

    def _on_update_checked(self, info) -> None:
        if isinstance(info, UpdateInfo):
            self._update_info = info
            self._update_banner.show_update(info)

    def _on_update_error(self, message: str) -> None:
        # Нет сети/GitHub недоступен — это не ошибка для пользователя:
        # каталог и установка модов должны работать и без проверки обновлений.
        logger.info("Проверка обновлений: %s", message)

    def _on_update_check_finished(self) -> None:
        if self._update_check_worker is not None:
            self._update_check_worker.deleteLater()
            self._update_check_worker = None

    def _install_update(self, installer_path) -> None:
        """Запускает тихую установку; установщик сам перезапустит приложение."""
        installer = Path(installer_path)
        if not installer.exists():
            QMessageBox.critical(self, "Обновление", "Установщик обновления не найден")
            return
        self._flash_status("Установка обновления — приложение перезапустится…", 8000)
        # Сначала полностью останавливаем фоновые задачи и закрываем файлы,
        # и только потом запускаем установщик: иначе он может упереться в
        # занятый DeadlockModManager.exe и тихо ничего не установить.
        self._update_banner.shutdown()
        self.shutdown_cleanup()
        try:
            launch_installer_and_restart(installer)
        except UpdateError as exc:
            QMessageBox.critical(self, "Обновление", str(exc))
            return
        QApplication.quit()

    # ------------------------------------------------------------ сайдбар
    def _build_sidebar(self) -> QWidget:
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        # Иначе QSS-фон (радиальная золотая подсветка сверху) не рисуется
        sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sidebar.setFixedWidth(250)
        root = QVBoxLayout(sidebar)
        root.setContentsMargins(16, 18, 16, 14)
        root.setSpacing(6)

        logo_row = QHBoxLayout()
        logo = QLabel()
        pixmap_path = asset("logo.png")
        if pixmap_path.exists():
            pixmap = QPixmap(str(pixmap_path)).scaled(
                44, 44,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            logo.setPixmap(pixmap)
            gold_glow(logo, blur=16, opacity=60)
        else:
            logo.setPixmap(_default_logo())
            gold_glow(logo, blur=16, opacity=60)
        logo_row.addWidget(logo)
        titles = QVBoxLayout()
        title = QLabel("DEADLOCK")
        title.setObjectName("logoTitle")
        gold_glow(title, blur=24, opacity=70)
        subtitle = QLabel("MOD MANAGER")
        subtitle.setObjectName("logoSub")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        logo_row.addLayout(titles)
        root.addLayout(logo_row)
        root.addSpacing(18)

        self._nav_buttons: list[QPushButton] = []
        for caption, index in (
            ("Каталог модов", 0),
            ("Установленные", 1),
            ("Настройки", 2),
        ):
            btn = QPushButton(caption)
            btn.setObjectName("nav")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=index: self._switch_page(i))
            self._nav_buttons.append(btn)
            root.addWidget(btn)

        root.addStretch(1)

        play_btn = QPushButton("ИГРАТЬ С МОДАМИ")
        play_btn.setObjectName("primary")
        play_btn.setProperty("class", "navBig")
        play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        play_btn.clicked.connect(self.play_with_mods)
        root.addWidget(play_btn)

        vanilla_btn = QPushButton("VANILLA (без модов)")
        vanilla_btn.setObjectName("navBig")
        vanilla_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        vanilla_btn.clicked.connect(self.play_vanilla)
        root.addWidget(vanilla_btn)

        restore_btn = QPushButton("Вернуть моды после Vanilla")
        restore_btn.setToolTip(
            "Если игра завершилась, а моды не вернулись — нажмите эту кнопку"
        )
        restore_btn.clicked.connect(self.restore_mods_now)
        root.addWidget(restore_btn)

        version = QLabel(f"v{__version__} · тема deadlockru.ru")
        version.setObjectName("dim")
        version.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        root.addWidget(version)
        return sidebar

    def _switch_page(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        for i, btn in enumerate(self._nav_buttons):
            btn.setChecked(i == index)
        if index == 1:
            self._installed_page.refresh()

    # ------------------------------------------------------------- запуск
    def _ensure_game_path(self) -> bool:
        path = self._settings.game_path
        if path and steam.is_game_dir(path):
            return True
        found = steam.find_game_dir()
        if found is not None:
            self._settings.game_path = str(found)
            self._settings.save()
            self._settings_page.sync_from_settings()
            self._update_status()
            self.tray_message("Путь найден", f"Deadlock: {found}")
            return True
        QMessageBox.warning(
            self,
            "Путь к игре",
            "Не удалось определить путь к Deadlock.\n\n"
            "Откройте «Настройки» и укажите папку игры вручную "
            "(steamapps/common/Deadlock).",
        )
        self._switch_page(2)
        return False

    def play_with_mods(self) -> None:
        """Кнопка «Играть с модами»: проверяет активные моды и запускает игру."""
        if not self._ensure_game_path():
            return
        if steam.is_game_running(self._settings.game_process_name):
            QMessageBox.information(
                self, "Deadlock", "Игра уже запущена."
            )
            return
        if self._mods.is_vanilla_active():
            # Прошлая Vanilla-сессия завершилась нештатно: сначала вернём моды,
            # иначе «Играть с модами» запустила бы игру без них.
            try:
                self._mods.restore_after_vanilla()
            except ModError as exc:
                QMessageBox.critical(self, "Vanilla", str(exc))
                return
            self._installed_page.refresh()
        if self._mods.count_enabled() == 0:
            answer = QMessageBox.question(
                self,
                "Активных модов нет",
                "Все моды отключены или не установлены.\nЗапустить Deadlock без модов?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        else:
            # После обновления Deadlock Steam заменяет gameinfo.gi, и игра
            # перестаёт читать addons. Восстанавливаем строку перед запуском.
            try:
                fixed = self._mods.ensure_mods_search_path()
            except ModError as exc:
                QMessageBox.critical(
                    self,
                    "Загрузка модов",
                    "Не удалось включить папку addons в gameinfo.gi.\n\n"
                    f"{exc}",
                )
                return
            if fixed:
                self._flash_status(
                    "gameinfo.gi обновлён — игра снова видит моды", 8000
                )
        if not steam.launch_game():
            QMessageBox.critical(
                self,
                "Запуск игры",
                "Не удалось открыть steam://rungameid/1422450.\n"
                "Проверьте, что Steam установлен и запущен.",
            )
            return
        self._flash_status("Запуск Deadlock (с модами)…", 8000)

    def play_vanilla(self) -> None:
        """Кнопка «Vanilla»: убирает моды, запускает игру, возвращает их после выхода."""
        if not self._ensure_game_path():
            return
        if steam.is_game_running(self._settings.game_process_name):
            QMessageBox.information(
                self,
                "Vanilla",
                "Сначала закройте Deadlock: нельзя убрать моды у запущенной игры.",
            )
            return
        try:
            moved = self._mods.disable_for_vanilla()
        except ModError as exc:
            QMessageBox.critical(self, "Vanilla", str(exc))
            return
        if not steam.launch_game():
            if moved:
                try:
                    self._mods.restore_after_vanilla()
                except ModError:
                    pass
            QMessageBox.critical(
                self,
                "Запуск игры",
                "Не удалось открыть steam://rungameid/1422450.\n"
                "Проверьте, что Steam установлен и запущен.",
            )
            return
        if moved:
            self._start_vanilla_watcher()
            self.tray_message(
                "Vanilla-режим",
                "Моды временно перенесены в addons_vanilla_backup "
                "и вернутся после выхода из игры.",
            )
            self._flash_status("Запуск Deadlock без модов…", 8000)
        else:
            self._flash_status("Запуск Deadlock (модов не было)…", 8000)

    def _start_vanilla_watcher(self) -> None:
        existing = self._vanilla_watcher
        if existing is not None and existing.isRunning():
            return  # повторный запуск Vanilla не должен пересоздавать поток
        self._vanilla_watcher = GameSessionWatcher(
            self._settings.game_process_name,
            self._settings.vanilla_watch_timeout,
            self,
        )
        self._vanilla_watcher.ended.connect(self._on_vanilla_session_ended)
        self._vanilla_watcher.finished.connect(
            lambda w=self._vanilla_watcher: self._on_vanilla_watcher_finished(w)
        )
        self._vanilla_watcher.start()

    def _on_vanilla_watcher_finished(self, worker) -> None:
        if self._vanilla_watcher is worker:
            self._vanilla_watcher = None
        worker.deleteLater()

    def _on_vanilla_session_ended(self, played: bool) -> None:
        try:
            restored = self._mods.restore_after_vanilla()
        except ModError as exc:
            self.tray_message("Ошибка", str(exc))
            return
        if not played:
            self.tray_message(
                "Vanilla",
                "Игра не запустилась за отведённое время; моды возвращены на место.",
            )
        elif restored:
            self.tray_message(
                "Моды возвращены",
                "Игра закрыта — файлы .vpk снова в game/citadel/addons.",
            )
        self._installed_page.refresh()

    def restore_mods_now(self) -> None:
        """Ручной возврат модов (на случай сбоя авто-возврата)."""
        try:
            restored = self._mods.restore_after_vanilla()
        except ModError as exc:
            QMessageBox.warning(self, "Vanilla", str(exc))
            return
        if restored:
            self.tray_message("Моды возвращены", "Файлы .vpk снова в папке addons.")
        else:
            QMessageBox.information(
                self, "Vanilla", "Резервная папка не найдена — моды уже на месте."
            )
        self._installed_page.refresh()

    # ------------------------------------------------------------- настройки
    def _on_settings_saved(self) -> None:
        self._client.base_url = self._settings.api_base_url.rstrip("/")
        self._client.mirror = self._settings.download_mirror.strip().rstrip("/")
        self._update_status()
        self._flash_status("Настройки сохранены", 5000)

    def handle_mmdl_url(self, url: str) -> bool:
        """Установка «в 1 клик» по ссылке GameBanana (deadlock-mod-manager://)."""
        if parse_mmdl_url(url) is None:
            return False
        # Без пути к игре скачивание закончилось бы ошибкой установки.
        if not self._ensure_game_path():
            return False
        self._switch_page(0)
        return self._mods_page.handle_mmdl_url(url)

    def handle_collection_url(self, url: str) -> bool:
        """Ссылка на сборку: открывает импорт с уже вставленным текстом."""
        if not parse_collection_link(url):
            return False
        self._open_collection_import(url)
        return True

    def _open_collection_import(self, prefill: str = "") -> None:
        if not self._ensure_game_path():
            return
        self._switch_page(0)
        self._mods_page.open_import_dialog(prefill)

    # ------------------------------------------------------------------- трей
    def set_tray(self, tray) -> None:
        self._tray = tray

    def tray_message(self, title: str, text: str) -> None:
        if self._tray is not None:
            self._tray.show_message(title, text)

    def show_from_tray(self) -> None:
        self.showNormal()
        self.activateWindow()
        self.raise_()

    # ------------------------------------------------------- закрытие/выход
    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        """Закрытие окна = сворачивание в трей (если включено в настройках)."""
        if self._settings.minimize_to_tray and not self._force_quit and self._tray:
            event.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray_message(
                    "Deadlock Mod Manager",
                    "Приложение свернуто в трей. Правый клик по иконке — меню, "
                    "двойной клик — открыть окно.",
                )
            return
        self._remember_window_size()
        event.accept()
        self.shutdown_cleanup()

    def _remember_window_size(self) -> None:
        try:
            self._settings.window_size = [self.width(), self.height()]
            self._settings.save()
        except Exception:  # noqa: BLE001 — размер окна не должен мешать выходу
            pass

    def force_quit(self) -> None:
        """Полное завершение приложения (иконка трея → «Выход»)."""
        self._force_quit = True
        self.close()
        QApplication.quit()  # quitOnLastWindowClosed=False, поэтому явно

    def shutdown_cleanup(self) -> None:
        """Безопасное завершение: остановить потоки и вернуть моды, если нужно."""
        self._force_quit = True
        if self._vanilla_watcher is not None and self._vanilla_watcher.isRunning():
            self._vanilla_watcher.stop()
            self._vanilla_watcher.wait(3000)
        update_worker = self._update_check_worker
        if update_worker is not None and update_worker.isRunning():
            # Не даём QThread уничтожиться во время сетевого запроса.
            update_worker.wait(3000)
            if update_worker.isRunning():
                update_worker.terminate()
                update_worker.wait(1000)
        try:
            self._mods_page.shutdown()
            self._installed_page.shutdown()
            self._settings_page.shutdown()
            self._update_banner.shutdown()
        except Exception:  # noqa: BLE001 — при выходе не роняем приложение
            pass
        try:
            if self._mods.is_vanilla_active() and not steam.is_game_running(
                self._settings.game_process_name
            ):
                self._mods.restore_after_vanilla()
        except Exception:  # noqa: BLE001 — при выходе не роняем приложение
            pass
