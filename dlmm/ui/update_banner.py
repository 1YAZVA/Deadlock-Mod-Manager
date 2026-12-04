# -*- coding: utf-8 -*-
"""Баннер «Доступно обновление» с загрузкой и установкой прямо в приложении."""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from dlmm import __version__
from dlmm.config import app_data_dir
from dlmm.core.updater import UpdateInfo
from dlmm.ui.widgets import human_size
from dlmm.ui.workers import UpdateDownloadWorker


class UpdateBanner(QFrame):
    """Небольшая плашка над страницами: версия, прогресс, «Обновить»."""

    install_ready = pyqtSignal(object)  # Path к скачанному установщику

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("updateBanner")
        self._info: UpdateInfo | None = None
        self._worker: UpdateDownloadWorker | None = None
        self._installer: Path | None = None
        self._closing = False

        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 14, 10)
        row.setSpacing(12)

        texts = QVBoxLayout()
        texts.setSpacing(2)
        self._title = QLabel("Доступно обновление")
        self._title.setObjectName("updateTitle")
        self._subtitle = QLabel("")
        self._subtitle.setObjectName("dim")
        self._subtitle.setWordWrap(True)
        texts.addWidget(self._title)
        texts.addWidget(self._subtitle)
        row.addLayout(texts, 1)

        self._progress = QProgressBar()
        self._progress.setObjectName("updateProgress")
        self._progress.setFixedWidth(190)
        self._progress.setTextVisible(True)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.hide()
        row.addWidget(self._progress)

        self._install_btn = QPushButton("Обновить")
        self._install_btn.setObjectName("primary")
        self._install_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._install_btn.clicked.connect(self._start_download)
        row.addWidget(self._install_btn)

        self._later_btn = QPushButton("Позже")
        self._later_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._later_btn.clicked.connect(self.hide)
        row.addWidget(self._later_btn)

        self.hide()

    # ------------------------------------------------------------- показ
    def show_update(self, info: UpdateInfo) -> None:
        self._info = info
        self._installer = None
        self._title.setText(f"Доступно обновление {info.display_version}")
        self._subtitle.setText(
            f"У вас v{__version__}. Нажмите «Обновить» — приложение само "
            "скачает и установит новую версию."
        )
        if info.notes:
            self._subtitle.setToolTip(info.notes)
        self._progress.hide()
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._install_btn.setText("Обновить")
        self._install_btn.setEnabled(True)
        self._later_btn.setEnabled(True)
        self._later_btn.show()
        self.show()

    # --------------------------------------------------------- загрузка
    def _start_download(self) -> None:
        info = self._info
        if info is None:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        if not info.installer_url:
            self._subtitle.setText(
                "В этом релизе нет установщика. Откройте страницу релиза на GitHub."
            )
            self._install_btn.setEnabled(False)
            return

        self._install_btn.setEnabled(False)
        self._later_btn.setEnabled(False)
        self._install_btn.setText("Загрузка…")
        self._progress.show()
        self._progress.setRange(0, 0)
        self._subtitle.setText("Скачивание обновления…")

        dest = app_data_dir() / "updates" / info.installer_name
        worker = UpdateDownloadWorker(info, dest, parent=self)
        self._worker = worker
        worker.progress.connect(self._on_progress)
        worker.done.connect(self._on_downloaded)
        worker.err.connect(self._on_error)
        worker.finished.connect(self._on_finished)
        worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            if self._progress.maximum() == 0:
                self._progress.setRange(0, 100)
            self._progress.setValue(min(100, int(done * 100 / total)))
            self._subtitle.setText(
                f"Скачивание обновления… {human_size(done)} из {human_size(total)}"
            )
        else:
            if self._progress.maximum() != 0:
                self._progress.setRange(0, 0)
            self._subtitle.setText(f"Скачивание обновления… {human_size(done)}")

    def _on_downloaded(self, path: Path) -> None:
        if self._closing:
            return
        self._installer = Path(path)
        self._progress.setRange(0, 100)
        self._progress.setValue(100)
        self._install_btn.setText("Установить")
        self._subtitle.setText("Обновление скачано — приложение перезапустится.")
        # Установку запускает главное окно: ему нужно корректно завершить
        # фоновые задачи и закрыть приложение.
        self.install_ready.emit(self._installer)

    def _on_error(self, message: str) -> None:
        if self._closing:
            return
        self._progress.hide()
        self._install_btn.setText("Повторить")
        self._install_btn.setEnabled(True)
        self._later_btn.setEnabled(True)
        self._subtitle.setText(f"Не удалось скачать обновление: {message}")

    def _on_finished(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None

    # ----------------------------------------------------------- выход
    def shutdown(self) -> None:
        self._closing = True
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            worker.wait(3000)
            if worker.isRunning():
                worker.terminate()
                worker.wait(1000)
