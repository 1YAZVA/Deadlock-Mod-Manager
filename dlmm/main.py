# -*- coding: utf-8 -*-
"""Сборка приложения: один экземпляр, тема, окно, трей, ссылки GameBanana."""
from __future__ import annotations

import logging
import sys
import time
import traceback

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon

from dlmm import __app_name__, __version__
from dlmm.api.gamebanana import GameBananaClient, parse_mmdl_url
from dlmm.config import APP_ID, Settings, log_path
from dlmm.core.collection import parse_collection_link
from dlmm.core.mods import ModManager, ModError
from dlmm.core import steam
from dlmm.paths import asset
from dlmm.ui.main_window import MainWindow, _default_logo
from dlmm.ui.theme import apply as apply_theme
from dlmm.ui.tray import TrayManager
from dlmm.ui.win_theme import DarkTitleBarFilter

logger = logging.getLogger("dlmm")


def _setup_logging() -> None:
    try:
        logging.basicConfig(
            filename=str(log_path()),
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    except OSError:
        logging.basicConfig(level=logging.INFO)


def _install_excepthook() -> None:
    def hook(exc_type, value, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, value, tb))
        logger.error("Необработанное исключение:\n%s", text)
        try:
            QMessageBox.critical(
                None,
                "Ошибка",
                f"Непредвиденная ошибка (подробности в логе):\n{value}",
            )
        except Exception:  # noqa: BLE001
            pass
        sys.__excepthook__(exc_type, value, tb)

    sys.excepthook = hook


def _window_icon():
    icon = QIcon()
    for name in ("icon.png", "icon.ico"):
        path = asset(name)
        if path.exists():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    return QIcon(_default_logo(64))


def _pending_urls(args: list[str]) -> list[str]:
    """Ссылки deadlock-mod-manager:// из командной строки (моды и сборки)."""
    return [
        arg
        for arg in args[1:]
        if parse_mmdl_url(arg) or parse_collection_link(arg)
    ]


def _single_instance(urls: list[str]):
    """Повторный запуск не создаёт второе окно, а активирует первое.

    Если приложение уже работает, ссылка «в 1 клик» передаётся ему через
    локальный сокет — иначе второй экземпляр молча завершался, и установка
    по кнопке GameBanana не происходила.
    """
    payload = "\n".join(["show", *urls]).encode("utf-8")
    socket = QLocalSocket()
    socket.connectToServer(APP_ID)
    if socket.waitForConnected(500):
        socket.write(payload)
        # На Windows данные остаются во внутреннем буфере Qt, пока их не
        # прочитает сервер; без ожидания второй процесс завершался и терял
        # ссылку. Ждём фактической отправки (первый экземпляр уже в event loop).
        deadline = time.monotonic() + 2.0
        app = QApplication.instance()
        while socket.bytesToWrite() > 0 and time.monotonic() < deadline:
            socket.waitForBytesWritten(50)
            if app is not None:
                app.processEvents()
        socket.disconnectFromServer()
        socket.waitForDisconnected(300)
        return None
    QLocalServer.removeServer(APP_ID)
    server = QLocalServer()
    if not server.listen(APP_ID):
        logger.warning("Не удалось запустить локальный сервер: %s", server.errorString())
    return server


def _handle_socket_message(window: MainWindow, text: str) -> None:
    """Показывает окно и запускает установку по переданным ссылкам."""
    window.show_from_tray()
    handled = False
    for line in text.splitlines():
        line = line.strip()
        if not line or line == "show":
            continue
        logger.info("Ссылка из второго экземпляра: %s", line)
        if window.handle_collection_url(line) or window.handle_mmdl_url(line):
            handled = True
    if not handled:
        logger.info("Локальное сообщение без ссылки: %r", text[:200])


def main(argv: list[str] | None = None) -> int:
    _setup_logging()
    args = list(sys.argv if argv is None else argv)
    logger.info("Запуск Deadlock Mod Manager %s", __version__)

    app = QApplication(args)
    app.setApplicationName(__app_name__)
    app.setApplicationVersion(__version__)
    app.setOrganizationName(APP_ID)
    app.setWindowIcon(_window_icon())
    apply_theme(app)
    # Тёмный системный заголовок вместо белой полосы над интерфейсом.
    dark_title_filter = DarkTitleBarFilter(app)
    app.installEventFilter(dark_title_filter)
    app._dark_title_filter = dark_title_filter  # noqa: SLF001 — держим ссылку
    _install_excepthook()

    urls = _pending_urls(args)
    server = _single_instance(urls)
    if server is None:
        logger.info("Приложение уже запущено — активируем существующее окно")
        return 0

    settings = Settings.load()
    client = GameBananaClient(settings.api_base_url, settings.download_mirror)
    mods = ModManager(settings)
    try:
        # Не создавать папку в произвольном/ошибочном пути.
        mods.prepare_game_folder()
    except ModError:
        logger.info("Путь к игре пока не подготовлен", exc_info=True)

    window = MainWindow(settings, client, mods)

    tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    tray = None
    if tray_available:
        tray = TrayManager(window, mods, settings)
        window.set_tray(tray)
        tray.show()
    else:
        # Без трея скрытое окно было бы недоступно: закрытие = выход.
        logger.warning("Системный трей недоступен — приложение работает как обычное окно")
        window.set_tray(None)
        app.setQuitOnLastWindowClosed(True)

    def _on_new_connection() -> None:
        sock = server.nextPendingConnection()
        if sock is None:
            return
        buffer = bytearray()

        def read_available() -> None:
            buffer.extend(bytes(sock.readAll()))

        def finish() -> None:
            text = bytes(buffer).decode("utf-8", errors="replace")
            sock.deleteLater()
            _handle_socket_message(window, text)

        sock.readyRead.connect(read_available)
        sock.disconnected.connect(finish)
        # Данные могли прийти до подключения обработчиков.
        read_available()

    server.newConnection.connect(_on_new_connection)

    # защита от «зависшего» Vanilla-режима: если прошлый запуск не вернул
    # моды (падение, выключение ПК) — восстанавливаем при старте
    if mods.is_vanilla_active():
        try:
            if steam.is_game_running(settings.game_process_name):
                window._start_vanilla_watcher()
            else:
                mods.restore_after_vanilla()
                window._installed_page.refresh()
                window._update_status()
                window.tray_message("Моды возвращены", "Моды восстановлены после предыдущей игровой сессии.")
        except Exception:  # noqa: BLE001
            logger.warning("Не удалось вернуть моды при старте", exc_info=True)

    flags = {arg.lower() for arg in args[1:]}
    start_hidden = ("--minimized" in flags or "--hidden" in flags) and tray_available
    if urls:
        window.show()
        for url in urls:
            QTimer.singleShot(
                400,
                lambda u=url: (
                    window.handle_collection_url(u)
                    or window.handle_mmdl_url(u)
                ),
            )
    elif start_hidden:
        window.hide()
    else:
        window.show()

    app.aboutToQuit.connect(window.shutdown_cleanup)
    exit_code = app.exec()
    server.close()
    logger.info("Завершение (код %s)", exit_code)
    return exit_code


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
