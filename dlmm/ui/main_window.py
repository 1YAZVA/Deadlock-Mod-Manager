# -*- coding: utf-8 -*-
"""Главное окно: боковая панель, навигация, кнопки запуска игры, Vanilla-логика."""
from __future__ import annotations

import logging
from pathlib import Path

from PyQt6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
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
from dlmm.ui.dashboard_page import DashboardPage
from dlmm.ui.profiles_page import ProfilesPage
from dlmm.ui.mod_updates_page import ModUpdatesPage
from dlmm.ui.diagnostics_page import DiagnosticsPage
from dlmm.ui.installed_page import InstalledPage
from dlmm.ui.mods_page import ModsPage
from dlmm.ui.mod_details import ModDetailsPage
from dlmm.ui.settings_page import SettingsPage
from dlmm.ui.theme import ACCENT, DIM, ON_ACCENT
from dlmm.ui.update_banner import UpdateBanner
from dlmm.ui.workers import ApiWorker, GameSessionWatcher
from dlmm.ui.window_chrome import WindowChrome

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


def _line_icon(name: str, dark: bool = False) -> QIcon:
    # Собственные нейтральные контурные символы, одинаково читаемые на Windows/Linux.
    shapes = {
        "home": '<path d="M3 11 12 3l9 8v9h-6v-6H9v6H3z"/>',
        "store": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
        "box": '<path d="m3 7 9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10"/>',
        "layers": '<path d="m3 7 9-5 9 5-9 5zM3 12l9 5 9-5M3 17l9 5 9-5"/>',
        "refresh": '<path d="M20 8a8 8 0 0 0-13-3L3 9m0-5v5h5m-4 7a8 8 0 0 0 13 3l4-4m0 5v-5h-5"/>',
        "shield": '<path d="m12 2 9 4v6c0 5-4 8-9 10-5-2-9-5-9-10V6zM8 12l3 3 5-6"/>',
        "settings": '<circle cx="12" cy="12" r="3"/><path d="M12 2v3m0 14v3M2 12h3m14 0h3M5 5l2 2m10 10 2 2M5 19l2-2M17 7l2-2"/><circle cx="12" cy="12" r="8"/>',
        "menu": '<path d="M4 5h16M4 12h16M4 19h16"/>',
        "play": '<circle cx="12" cy="12" r="9"/><path d="m10 8 6 4-6 4z"/>',
    }
    icon = QIcon()
    for active, colour in ((False, ON_ACCENT if dark else DIM), (True, ON_ACCENT)):
        svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><g stroke="{colour}" stroke-width="1.7" fill="none" stroke-linecap="round" stroke-linejoin="round">{shapes[name]}</g></svg>'
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        pix = QPixmap(48, 48)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        renderer.render(painter)
        painter.end()
        pix.setDevicePixelRatio(2)
        icon.addPixmap(pix, QIcon.Mode.Normal, QIcon.State.On if active else QIcon.State.Off)
    return icon


class MainWindow(QMainWindow):
    """Окно приложения: сайдбар с логотипом и страницами + кнопки запуска."""

    def __init__(self, settings: Settings, client, mods: ModManager) -> None:
        super().__init__()
        self._settings = settings
        self._client = client
        self._mods = mods
        self._tray = None
        self._force_quit = False
        self._shutdown_started = False
        self._tray_hint_shown = False
        self._vanilla_watcher: GameSessionWatcher | None = None
        self._update_check_worker: ApiWorker | None = None
        self._update_info: UpdateInfo | None = None
        self._manual_update_check = False
        self._mod_updates_count: int | None = None
        self._queue_count = 0
        self._mod_updates_dirty = False
        self._installed_signature = None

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
        self._detail_page = None
        self._detail_origin = 0
        self._detail_scroll = []
        self._mods_page = ModsPage(settings, client, mods)
        self._installed_page = InstalledPage(settings, mods, client)
        self._settings_page = SettingsPage(settings, client, mods)
        self._downloads_panel = DownloadsPanel()
        self._dashboard_page = DashboardPage(settings, client, mods)
        self._profiles_page = ProfilesPage(settings, mods, can_change=self._can_change_game_files)
        self._mod_updates_page = ModUpdatesPage(settings, client, mods)
        self._diagnostics_page = DiagnosticsPage(settings, mods, can_change=self._can_change_game_files)
        self._mods_page.set_downloads_panel(self._downloads_panel)
        self._mods_page.installed_changed.connect(self._installed_page.refresh)
        self._installed_page.changed.connect(self._mods_page.sync_installed_state)
        self._installed_page.import_requested.connect(self._open_collection_import)
        self._installed_page.repair_requested.connect(self.repair_mods)
        self._installed_page.changed.connect(self._update_status)
        self._installed_page.changed.connect(self._on_installed_files_changed)
        self._installed_page.details_requested.connect(self._open_mod_details)
        self._mods_page.details_requested.connect(self._open_mod_details)
        self._mods_page.installed_changed.connect(self._update_status)
        self._mods_page.installed_changed.connect(self._sync_detail_state)
        self._installed_page.changed.connect(self._sync_detail_state)
        self._settings_page.saved.connect(self._on_settings_saved)
        self._settings_page.repair_requested.connect(self.repair_mods)
        self._settings_page.update_requested.connect(lambda: self._check_updates(manual=True))
        self._stack.addWidget(self._mods_page)
        self._stack.addWidget(self._installed_page)
        self._stack.addWidget(self._settings_page)
        self._stack.addWidget(self._dashboard_page)
        self._stack.addWidget(self._profiles_page)
        self._stack.addWidget(self._mod_updates_page)
        self._stack.addWidget(self._diagnostics_page)

        self._dashboard_page.catalog_requested.connect(lambda: self._switch_page(0))
        self._dashboard_page.install_requested.connect(self._install_from_dashboard)
        self._dashboard_page.details_requested.connect(self._open_mod_details)
        self._dashboard_page.profiles_requested.connect(lambda: self._switch_page(4))
        self._dashboard_page.updates_requested.connect(lambda: self._switch_page(5))
        self._dashboard_page.diagnostics_requested.connect(lambda: self._switch_page(6))
        self._profiles_page.changed.connect(self._after_profile_or_diagnostic_change)
        self._diagnostics_page.changed.connect(self._after_profile_or_diagnostic_change)
        self._diagnostics_page.repair_requested.connect(self.repair_mods)
        self._mod_updates_page.update_requested.connect(self._queue_mod_update)
        self._mod_updates_page.stats_changed.connect(self._on_mod_update_stats)
        self._mods_page.queue_changed.connect(self._on_queue_changed)
        self._mods_page.installed_changed.connect(self._on_installed_files_changed)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        self._update_banner = UpdateBanner()
        self._update_banner.install_ready.connect(self._install_update)
        content_layout.addWidget(self._build_launch_toolbar())
        content_layout.addWidget(self._update_banner)
        content_layout.addWidget(self._stack, 1)
        # Панель загрузок внизу окна (как в Steam): видна, пока идёт
        # скачивание, и не перекрывает каталог отдельным окном.
        content_layout.addWidget(self._downloads_panel)
        layout.addWidget(content, 1)
        self.setCentralWidget(central)
        self._installed_signature = self._mod_file_signature()

        self._update_status()
        self._switch_page(3)
        # Проверяем обновления установленных модов отдельно от обновления самой программы.
        QTimer.singleShot(4500, self._check_mod_updates_if_installed)
        # Проверка обновлений не должна задерживать первый показ каталога.
        QTimer.singleShot(2500, self._check_updates)

    def _update_status(self) -> None:
        """Постоянная строка состояния: где лежат моды и источники данных."""
        raw = (self._settings.game_path or "").strip()
        resolved = steam.normalize_game_dir(raw) if raw else None
        if resolved is not None:
            where = f"Моды: {resolved / 'game' / 'citadel' / 'addons'}"
        elif raw:
            where = "Путь к игре недоступен. Найдите игру в настройках."
        else:
            where = "Путь к игре не задан — откройте «Настройки»"
        self.statusBar().showMessage(where)
        self._restore_btn.setVisible(self._mods.is_vanilla_active())
        if self._mods.is_vanilla_active():
            self._game_mode_label.setText("Моды временно отключены")
        elif resolved is not None:
            self._game_mode_label.setText(f"Модов активно: {self._mods.count_enabled()}")
        else:
            self._game_mode_label.setText("Игра ещё не найдена")
        if hasattr(self, "_dashboard_page"):
            self._refresh_dashboard_stats()

    def _flash_status(self, text: str, ms: int = 5000) -> None:
        """Временное сообщение, после которого возвращается путь к модам."""
        self.statusBar().showMessage(text, ms)
        QTimer.singleShot(ms + 150, self._restore_status)

    def _restore_status(self) -> None:
        # Не затираем более новое сообщение, показанное после нас.
        if not self.statusBar().currentMessage():
            self._update_status()

    # ------------------------------------------------------------ обновления
    def _check_updates(self, manual: bool = False) -> None:
        """Фоновая проверка GitHub Releases (не блокирует интерфейс)."""
        if self._force_quit or (not manual and not self._settings.check_updates):
            return
        if self._update_check_worker is not None and self._update_check_worker.isRunning():
            return
        self._manual_update_check = manual
        if manual:
            self._flash_status("Проверяем GitHub Releases…", 8000)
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
            self._flash_status("Доступна новая версия", 8000)
        elif self._manual_update_check:
            self._flash_status(f"Уже установлена актуальная версия v{__version__}", 8000)

    def _on_update_error(self, message: str) -> None:
        # Нет сети/GitHub недоступен — это не ошибка для пользователя:
        # каталог и установка модов должны работать и без проверки обновлений.
        logger.info("Проверка обновлений: %s", message)
        if self._manual_update_check:
            self._flash_status("Не удалось проверить обновления. Проверьте подключение к GitHub.", 10000)

    def _on_update_check_finished(self) -> None:
        self._manual_update_check = False
        if self._update_check_worker is not None:
            self._update_check_worker.deleteLater()
            self._update_check_worker = None

    def _install_update(self, installer_path) -> None:
        """Запускает тихую установку; установщик сам перезапустит приложение."""
        installer = Path(installer_path)
        if not installer.exists():
            QMessageBox.critical(self, "Обновление", "Установщик обновления не найден")
            return
        if not self._can_change_game_files():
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
        self._sidebar = sidebar
        self._sidebar_collapsed = False
        sidebar.setObjectName("sidebar")
        sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        sidebar.setFixedWidth(218)
        root = QVBoxLayout(sidebar)
        root.setContentsMargins(12, 16, 12, 12)
        root.setSpacing(8)
        self._sidebar_root = root

        logo_row = QHBoxLayout()
        logo_row.setSpacing(9)
        logo = QLabel()
        pixmap_path = asset("logo.png")
        if pixmap_path.exists():
            pixmap = QPixmap(str(pixmap_path)).scaled(
                36, 36, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            logo.setPixmap(pixmap)
        else:
            logo.setPixmap(_default_logo(36))
        logo.setFixedSize(38, 40)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo_row.addWidget(logo)
        self._sidebar_titles = QWidget()
        titles = QVBoxLayout(self._sidebar_titles)
        titles.setContentsMargins(0, 0, 0, 0)
        titles.setSpacing(2)
        title = QLabel("DEADLOCK//RU")
        title.setObjectName("launcherBrand")
        subtitle = QLabel("MOD MANAGER")
        subtitle.setObjectName("launcherBrandSub")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        logo_row.addWidget(self._sidebar_titles, 1)
        root.addLayout(logo_row)
        root.addSpacing(8)

        nav_scroll = QScrollArea()
        nav_scroll.setWidgetResizable(True)
        nav_scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav_scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; } QWidget#navContent { background: transparent; }")
        nav_host = QWidget()
        nav_host.setObjectName("navContent")
        nav_layout = QVBoxLayout(nav_host)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(4)
        self._nav_buttons: list[QPushButton] = []
        self._nav_indices: list[int] = []
        self._nav_group_labels = []
        groups = (
            ("ОБЗОР", (("Главная", 3, "home"), ("Каталог модов", 0, "store"))),
            ("КОЛЛЕКЦИЯ", (("Мои моды", 1, "box"), ("Профили сборок", 4, "layers"),
                            ("Обновления модов", 5, "refresh"))),
            ("ИНСТРУМЕНТЫ", (("Диагностика", 6, "shield"), ("Настройки", 2, "settings"))),
        )
        for group, links in groups:
            heading = QLabel(group)
            heading.setObjectName("navGroup")
            self._nav_group_labels.append(heading)
            nav_layout.addWidget(heading)
            for caption, index, icon in links:
                btn = QPushButton(caption)
                btn.setProperty("fullLabel", caption)
                btn.setToolTip(caption)
                btn.setAccessibleName(caption)
                btn.setObjectName("nav")
                btn.setIcon(_line_icon(icon))
                btn.setIconSize(QSize(19, 19))
                btn.setCheckable(True)
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                btn.clicked.connect(lambda _=False, i=index: self._switch_page(i))
                self._nav_buttons.append(btn)
                self._nav_indices.append(index)
                if index == 5:
                    self._mod_updates_nav = btn
                nav_layout.addWidget(btn)
            nav_layout.addSpacing(7)
        nav_layout.addStretch(1)
        nav_scroll.setWidget(nav_host)
        nav_scroll.setMinimumHeight(80)
        root.addWidget(nav_scroll, 1)

        self._sidebar_footer = QWidget()
        footer = QVBoxLayout(self._sidebar_footer)
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(5)
        repair_btn = QPushButton("Починить моды")
        self._sidebar_repair_btn = repair_btn
        repair_btn.setAccessibleName("Починить моды")
        repair_btn.setIcon(_line_icon("shield"))
        repair_btn.setIconSize(QSize(17, 17))
        repair_btn.setObjectName("launcherUtility")
        repair_btn.setToolTip("Проверить папку, подключение модов и файлы VPK. Не переустанавливает игру.")
        repair_btn.clicked.connect(self.repair_mods)
        footer.addWidget(repair_btn)
        version = QLabel(f'<a href="https://deadlockru.ru/" style="color: {ACCENT}; text-decoration: none;">deadlockru.ru</a> · v{__version__}')
        self._sidebar_version = version
        version.setOpenExternalLinks(True)
        version.setObjectName("launcherVersion")
        version.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        footer.addWidget(version)
        root.addWidget(self._sidebar_footer)
        self._collapse_btn = QPushButton("Свернуть меню")
        self._collapse_btn.setIcon(_line_icon("menu"))
        self._collapse_btn.setIconSize(QSize(18, 18))
        self._collapse_btn.setObjectName("launcherUtility")
        self._collapse_btn.setToolTip("Свернуть меню")
        self._collapse_btn.setAccessibleName("Свернуть меню")
        self._collapse_btn.clicked.connect(self._toggle_sidebar)
        root.addWidget(self._collapse_btn)
        return sidebar

    def _toggle_sidebar(self) -> None:
        self._sidebar_collapsed = not self._sidebar_collapsed
        collapsed = self._sidebar_collapsed
        self._sidebar.setFixedWidth(66 if collapsed else 218)
        self._sidebar_root.setContentsMargins(9 if collapsed else 12, 16, 9 if collapsed else 12, 12)
        self._sidebar_titles.setVisible(not collapsed)
        self._sidebar_version.setVisible(not collapsed)
        self._sidebar_repair_btn.setText("" if collapsed else "Починить моды")
        for label in self._nav_group_labels:
            label.setVisible(not collapsed)
        for btn in self._nav_buttons:
            btn.setText("" if collapsed else str(btn.property("fullLabel")))
            btn.setProperty("collapsed", collapsed)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._collapse_btn.setText("" if collapsed else "Свернуть меню")
        self._collapse_btn.setToolTip("Развернуть меню" if collapsed else "Свернуть меню")
        self._collapse_btn.setAccessibleName(self._collapse_btn.toolTip())

    def _build_launch_toolbar(self) -> QWidget:
        toolbar = QFrame()
        toolbar.setObjectName("launchToolbar")
        row = QHBoxLayout(toolbar)
        row.setContentsMargins(18, 9, 18, 9)
        row.setSpacing(10)
        state = QVBoxLayout()
        state.setSpacing(2)
        title = QLabel("DEADLOCK  /  STEAM")
        title.setObjectName("launchKicker")
        state.addWidget(title)
        self._game_mode_label = QLabel("Проверяем папку игры…")
        self._game_mode_label.setObjectName("launchStatus")
        self._game_mode_label.setWordWrap(True)
        state.addWidget(self._game_mode_label)
        row.addLayout(state, 1)
        self._restore_btn = QPushButton("Восстановить моды")
        self._restore_btn.setObjectName("gold")
        self._restore_btn.setToolTip("Возвращает временно убранные моды, если игра уже закрыта.")
        self._restore_btn.clicked.connect(self.restore_mods_now)
        self._restore_btn.hide()
        row.addWidget(self._restore_btn)
        vanilla_btn = QPushButton("Играть без модов")
        vanilla_btn.setObjectName("launchSecondary")
        vanilla_btn.setIcon(_line_icon("play"))
        vanilla_btn.setIconSize(QSize(16, 16))
        vanilla_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        vanilla_btn.setToolTip("Моды не удаляются. После закрытия игры они вернутся автоматически.")
        vanilla_btn.clicked.connect(self.play_vanilla)
        row.addWidget(vanilla_btn)
        play_btn = QPushButton("Играть с модами")
        play_btn.setObjectName("primary")
        play_btn.setIcon(_line_icon("play", dark=True))
        play_btn.setIconSize(QSize(16, 16))
        play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        play_btn.clicked.connect(self.play_with_mods)
        row.addWidget(play_btn)
        self._window_chrome = WindowChrome(self, toolbar, row, (title, self._game_mode_label))
        return toolbar

    def _switch_page(self, index: int) -> None:
        self._discard_mod_details()
        self._stack.setCurrentIndex(index)
        for i, btn in zip(self._nav_indices, self._nav_buttons):
            btn.setChecked(i == index)
        if index == 1:
            self._installed_page.refresh()
        elif index == 3:
            self._refresh_dashboard_stats()
        elif index == 4:
            self._profiles_page.refresh()
        elif index == 5:
            self._mod_updates_page.ensure_loaded()
        elif index == 6:
            self._diagnostics_page.refresh()

    def _open_mod_details(self, record) -> None:
        if self._detail_page is not None:
            return
        self._detail_origin = self._stack.currentIndex()
        origin = self._stack.currentWidget()
        self._detail_scroll = [(bar, bar.value()) for area in origin.findChildren(QScrollArea)
                               for bar in (area.verticalScrollBar(), area.horizontalScrollBar())]
        page = ModDetailsPage(record)
        page.set_origin_label({0: "КАТАЛОГ", 1: "МОИ МОДЫ", 3: "ГЛАВНАЯ"}.get(self._detail_origin, ""))
        self._detail_page = page
        self._stack.addWidget(page)
        page.back_requested.connect(self._back_from_mod_details)
        page.retry_requested.connect(lambda: self._mods_page.load_mod_details(page))
        page.install_requested.connect(self._install_from_details)
        page.set_favorite(self._mods_page.is_favorite(record))
        page.favorite_requested.connect(self._mods_page._on_favorite_toggled)
        page.update_translation_requested.connect(lambda profile: self._mods_page.load_update_translation(page, profile))
        self._stack.setCurrentWidget(page)
        self._sync_detail_state()
        self._mods_page.load_mod_details(page)

    def _discard_mod_details(self) -> None:
        page = self._detail_page
        if page is not None:
            self._mods_page.cancel_update_translation(page)
            self._detail_page = None
            self._stack.removeWidget(page)
            page.deleteLater()

    def _back_from_mod_details(self) -> None:
        # Do not refresh or reconstruct the originating section; restore scroll
        # positions as soon as the old page is displayed again.
        if self._detail_page is None:
            return
        saved = self._detail_scroll
        if self._detail_origin == 3:
            self._dashboard_page._preserve_next_show = True
        self._stack.setCurrentIndex(self._detail_origin)
        self._discard_mod_details()
        for bar, value in saved:
            bar.setValue(value)
        def restore():
            for bar, value in saved:
                try:
                    bar.setValue(value)
                except RuntimeError:
                    pass
        QTimer.singleShot(0, restore)

    def _sync_detail_state(self) -> None:
        if self._detail_page is not None:
            self._detail_page.set_install_state(*self._mods_page.detail_install_state(self._detail_page.record))

    def _install_from_details(self, record, file_id) -> None:
        if not any(self._mods_page.detail_install_state(record)):
            self._mods_page._request_profile(record, file_id)
        self._sync_detail_state()

    def _refresh_dashboard_stats(self) -> None:
        self._dashboard_page.refresh_stats(self._queue_count, self._mod_updates_count)

    def _on_queue_changed(self, count: int) -> None:
        self._queue_count = count
        self._sync_detail_state()
        self._refresh_dashboard_stats()
        if count == 0 and self._mod_updates_dirty:
            QTimer.singleShot(800, self._refresh_dirty_updates)

    def _on_mod_update_stats(self, count) -> None:
        self._mod_updates_count = count if isinstance(count, int) and count >= 0 else None
        suffix = f"  ·  {count}" if self._mod_updates_count else ""
        self._mod_updates_nav.setProperty("fullLabel", "Обновления модов" + suffix)
        self._mod_updates_nav.setToolTip("Обновления модов" + suffix)
        self._mod_updates_nav.setText("" if self._sidebar_collapsed else "Обновления модов" + suffix)
        self._refresh_dashboard_stats()

    def _check_mod_updates_if_installed(self) -> None:
        if not self._force_quit and self._queue_count == 0 and not self._mods.is_vanilla_active() and self._mods.list_installed():
            self._mod_updates_dirty = False
            self._mod_updates_page.refresh()

    def _install_from_dashboard(self, record) -> None:
        self._switch_page(0)
        self._mods_page._on_install_clicked(record)

    def _queue_mod_update(self, record, file_id) -> None:
        if steam.is_game_running(self._settings.game_process_name) or self._mods.is_vanilla_active():
            QMessageBox.information(self, "Обновление мода", "Закройте Deadlock и восстановите моды перед обновлением.")
            return
        if not self._mods.is_installed(record.mod_id, record.model):
            QMessageBox.information(self, "Обновление мода", "Мод уже отсутствует. Обновите список.")
            self._mod_updates_page.refresh()
            return
        self._mods_page._request_profile(record, file_id)

    def _after_profile_or_diagnostic_change(self) -> None:
        self._installed_page.refresh()
        self._mods_page.sync_installed_state()
        self._update_status()

    def _mod_file_signature(self):
        # Переключение профилей/тумблеров не меняет версии файлов.
        return frozenset((m.model.casefold(), m.mod_id, m.file_id,
                          m.source_md5, m.source_date_added, m.file_name)
                         for m in self._mods.list_installed())

    def _on_installed_files_changed(self) -> None:
        signature = self._mod_file_signature()
        if signature == self._installed_signature:
            return
        self._installed_signature = signature
        # После обновления файла старые результаты больше недействительны.
        self._mod_updates_dirty = True
        self._mod_updates_page.invalidate()
        self._on_mod_update_stats(None)
        if self._queue_count == 0:
            QTimer.singleShot(800, self._refresh_dirty_updates)

    def _refresh_dirty_updates(self):
        if not self._force_quit and self._queue_count == 0 and self._mod_updates_dirty and not self._mods.is_vanilla_active():
            self._mod_updates_dirty = False
            self._mod_updates_page.refresh()

    # ------------------------------------------------------------- запуск
    def _ensure_game_path(self) -> bool:
        old_path = self._settings.game_path
        try:
            self._mods.prepare_game_folder()
        except ModError as exc:
            QMessageBox.warning(self, "Папка Deadlock", str(exc))
            self._switch_page(2)
            return False
        if self._settings.game_path != old_path:
            self._settings_page.sync_from_settings()
        self._update_status()
        return True

    def _can_change_game_files(self) -> bool:
        if steam.is_game_running(self._settings.game_process_name):
            QMessageBox.information(self, "Deadlock запущена", "Закройте игру перед изменением файлов модов.")
            return False
        if self._vanilla_watcher is not None and self._vanilla_watcher.isRunning():
            QMessageBox.information(self, "Запуск без модов", "Дождитесь окончания игровой сессии или ожидания запуска.")
            return False
        if self._mods_page.has_install_work():
            QMessageBox.information(self, "Загрузка модов", "Дождитесь окончания загрузок и установки.")
            return False
        return True

    def repair_mods(self) -> None:
        """Диагностика и безопасное восстановление файлов менеджера."""
        if not self._can_change_game_files():
            return
        try:
            report = self._mods.repair_mod_setup()
        except ModError as exc:
            QMessageBox.warning(self, "Починить моды", str(exc))
            self._installed_page.refresh()
            self._update_status()
            return
        self._settings_page.sync_from_settings()
        self._after_profile_or_diagnostic_change()
        self._on_installed_files_changed()
        if self._stack.currentIndex() == 6:
            self._diagnostics_page.refresh()
        lines = [
            f"Папка игры: {report.game_path}",
            "Папка модов проверена.",
            "Подключение в gameinfo.gi: " + ("восстановлено" if report.search_path_repaired else "исправно"),
            f"Файлов переименовано: {len(report.renamed)}",
        ]
        if report.restored_vanilla:
            lines.append("Временно отключённые моды возвращены.")
        if report.disabled:
            lines.append("Отключены проблемные наборы: " + ", ".join(report.disabled))
        if report.warnings:
            lines.append(f"Предупреждений: {len(report.warnings)}. Откройте подробности ниже.")
        lines.append("Если камера всё ещё сломана, запустите игру без модов и включайте моды по очереди: несовместимую модель нельзя автоматически исправить.")
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Проверка модов завершена")
        dialog.setIcon(QMessageBox.Icon.Warning if report.warnings else QMessageBox.Icon.Information)
        dialog.setText("\n\n".join(lines))
        if report.warnings:
            dialog.setDetailedText("\n\n".join(report.warnings))
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.exec()

    def play_with_mods(self) -> None:
        """Кнопка «Играть с модами»: проверяет активные моды и запускает игру."""
        if not self._can_change_game_files() or not self._ensure_game_path():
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
        self._flash_status("Запуск Deadlock…", 8000)

    def play_vanilla(self) -> None:
        """Кнопка «Vanilla»: убирает моды, запускает игру, возвращает их после выхода."""
        if not self._can_change_game_files() or not self._ensure_game_path():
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
        if self._mods.is_vanilla_active():
            self._start_vanilla_watcher()
            self._update_status()
            self._installed_page.refresh()
            self.tray_message(
                "Игра без модов",
                "Моды временно отключены и вернутся после выхода из игры.",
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
        self._update_status()

    def restore_mods_now(self) -> None:
        """Ручной возврат модов (на случай сбоя авто-возврата)."""
        if not self._can_change_game_files():
            return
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
        self._update_status()

    # ------------------------------------------------------------- настройки
    def _on_settings_saved(self) -> None:
        self._client.base_url = self._settings.api_base_url.rstrip("/")
        self._client.mirror = self._settings.download_mirror.strip().rstrip("/")
        self._installed_page.refresh()
        self._on_installed_files_changed()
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
            normal = self.normalGeometry().size() if self.isMaximized() else self.size()
            self._settings.window_size = [normal.width(), normal.height()]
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
        if self._shutdown_started:
            return
        self._shutdown_started = True
        self._force_quit = True
        vanilla_waiting = self._vanilla_watcher is not None and self._vanilla_watcher.isRunning()
        if vanilla_waiting:
            self._vanilla_watcher.stop()
            self._vanilla_watcher.wait(3000)
        update_worker = self._update_check_worker
        if update_worker is not None and update_worker.isRunning():
            # Не даём QThread уничтожиться во время сетевого запроса.
            update_worker.wait(3000)
            if update_worker.isRunning():
                update_worker.terminate()
                update_worker.wait(1000)
        # Даже если один виджет не смог завершить работу, остальные потоки
        # должны получить сигнал завершения.
        for page in (self._mods_page, self._installed_page, self._settings_page,
                     self._dashboard_page, self._profiles_page,
                     self._mod_updates_page, self._diagnostics_page, self._update_banner):
            try:
                shutdown = getattr(page, "shutdown", None)
                if shutdown is not None:
                    shutdown()
            except Exception:
                logger.warning("Ошибка завершения фоновой задачи", exc_info=True)
        try:
            if not vanilla_waiting and self._mods.is_vanilla_active() and not steam.is_game_running(
                self._settings.game_process_name
            ):
                self._mods.restore_after_vanilla()
        except Exception:  # noqa: BLE001 — при выходе не роняем приложение
            pass
