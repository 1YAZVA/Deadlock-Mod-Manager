# -*- coding: utf-8 -*-
"""Тесты UI-независимой части: передача ссылок «в 1 клик» между экземплярами."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtNetwork import QLocalServer
    from PyQt6.QtWidgets import QApplication
except ImportError:  # pragma: no cover — PyQt6 не установлен
    QApplication = None  # type: ignore[assignment]


@unittest.skipIf(QApplication is None, "PyQt6 не установлен")
class SingleInstanceTests(unittest.TestCase):
    def setUp(self) -> None:
        from dlmm import main as dlmm_main

        self.app = QApplication.instance() or QApplication(["test"])
        # Уникальное имя канала: иначе тест может подключиться к реально
        # запущенному менеджеру вместо тестового сервера.
        self._main = dlmm_main
        self._old_app_id = dlmm_main.APP_ID
        self.server_name = f"{self._old_app_id}.test.{os.getpid()}"
        dlmm_main.APP_ID = self.server_name
        QLocalServer.removeServer(self.server_name)
        self.server = QLocalServer()
        self.assertTrue(self.server.listen(self.server_name))

    def tearDown(self) -> None:
        self.server.close()
        QLocalServer.removeServer(self.server_name)
        self._main.APP_ID = self._old_app_id

    def test_url_is_forwarded_to_running_instance(self) -> None:
        from PyQt6.QtCore import QTimer

        from dlmm.main import _single_instance

        url = "deadlock-mod-manager:https://gamebanana.com/mmdl/1914510,Mod,711092"
        received: list[bytes] = []
        sockets: list = []

        def on_connection() -> None:
            socket = self.server.nextPendingConnection()
            if socket is None:
                return
            sockets.append(socket)
            socket.readyRead.connect(lambda: received.append(bytes(socket.readAll())))
            # Данные могли прийти до подключения обработчика readyRead.
            if socket.bytesAvailable():
                received.append(bytes(socket.readAll()))
            socket.disconnected.connect(self.app.quit)

        self.server.newConnection.connect(on_connection)
        QTimer.singleShot(300, lambda: _single_instance([url]))
        QTimer.singleShot(5000, self.app.quit)
        self.app.exec()

        payload = b"".join(received).decode("utf-8")
        self.assertTrue(payload.startswith("show"), payload)
        self.assertIn("mmdl/1914510,Mod,711092", payload)

    def test_pending_urls_extracts_only_mmdl(self) -> None:
        from dlmm.main import _pending_urls

        args = [
            "run.py",
            "--hidden",
            "deadlock-mod-manager:https://gamebanana.com/mmdl/10,Mod,20",
            "https://example.com/",
        ]
        self.assertEqual(
            _pending_urls(args),
            ["deadlock-mod-manager:https://gamebanana.com/mmdl/10,Mod,20"],
        )
        self.assertEqual(_pending_urls(["run.py"]), [])


if __name__ == "__main__":
    unittest.main()
