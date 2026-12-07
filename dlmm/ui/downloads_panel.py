# -*- coding: utf-8 -*-
"""Панель загрузок в главном окне — как в Steam, без отдельных окон.

Раньше каждая загрузка открывала своё окно прогресса. Теперь все загрузки
живут в одном блоке внизу окна: видно имя мода, прогресс, скорость, можно
отменить или повторить, а каталог остаётся полностью доступным.
"""
from __future__ import annotations

import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from dlmm.ui.widgets import human_size


class DownloadRow(QFrame):
    """Одна строка загрузки: имя, прогресс, статус и действие."""

    cancel_requested = pyqtSignal(int)
    retry_requested = pyqtSignal(int)
    dismiss_requested = pyqtSignal(int)

    def __init__(self, token: int, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.token = token
        self._last_time = time.monotonic()
        self._last_done = 0
        self._state = "active"
        self.setObjectName("downloadRow")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.name_label = QLabel(title)
        self.name_label.setObjectName("downloadName")
        # Длинные имена модов не должны растягивать панель на пол-экрана.
        self.name_label.setWordWrap(False)
        self.name_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        head.addWidget(self.name_label, 1)
        self.action_btn = QPushButton("Отмена")
        self.action_btn.setObjectName("downloadAction")
        self.action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action_btn.clicked.connect(self._on_action)
        head.addWidget(self.action_btn)
        layout.addLayout(head)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.progress.setTextVisible(True)
        layout.addWidget(self.progress)

        self.status_label = QLabel("Соединение…")
        self.status_label.setObjectName("downloadStatus")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

    def _on_action(self) -> None:
        if self._state == "active":
            self.action_btn.setEnabled(False)
            self.status_label.setText("Отмена…")
            self.cancel_requested.emit(self.token)
        elif self._state == "failed":
            self.retry_requested.emit(self.token)
        else:
            self.dismiss_requested.emit(self.token)

    def set_progress(self, done: int, total: int) -> None:
        if self._state != "active":
            return
        if total > 0:
            if self.progress.maximum() == 0:
                self.progress.setRange(0, 100)
            self.progress.setValue(min(100, int(done * 100 / total)))
        now = time.monotonic()
        dt = now - self._last_time
        if dt >= 0.4:
            speed = (done - self._last_done) / dt
            self._last_time, self._last_done = now, done
            if total:
                text = (
                    f"{human_size(done)} из {human_size(total)}"
                    f" · {human_size(speed)}/с"
                )
            else:
                text = f"{human_size(done)} · {human_size(speed)}/с"
            self.status_label.setText(text)
        if total <= 0 and self.progress.maximum() != 0:
            # Размер неизвестен — показываем «бегущую» полосу.
            self.progress.setRange(0, 0)

    def finish(self, message: str = "Установлено") -> None:
        self._state = "done"
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.status_label.setText(message)
        self.status_label.setObjectName("downloadOk")
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        self.action_btn.setText("Убрать")
        self.action_btn.setEnabled(True)

    def fail(self, message: str, retryable: bool = True) -> None:
        self._state = "failed"
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status_label.setText(message)
        self.status_label.setObjectName("downloadError")
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        if retryable:
            self.action_btn.setText("Повторить")
        else:
            self.action_btn.setText("Убрать")
            self._state = "done"
        self.action_btn.setEnabled(True)

    def cancelled(self) -> None:
        self._state = "cancelled"
        self.progress.setRange(0, 100)
        self.status_label.setText("Отменено")
        self.action_btn.hide()


class DownloadsPanel(QFrame):
    """Единый список загрузок; сам скрывается, когда загрузок нет."""

    cancel_requested = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("downloadsPanel")
        self._rows: dict[int, DownloadRow] = {}
        self._expanded = True
        self._retry_actions: dict[int, object] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 6, 14, 8)
        root.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(8)
        self._title = QLabel("Загрузки")
        self._title.setObjectName("downloadsTitle")
        head.addWidget(self._title)
        self._count = QLabel()
        self._count.setObjectName("dim")
        head.addWidget(self._count)
        head.addStretch(1)
        self._collapse_btn = QPushButton("Свернуть")
        self._collapse_btn.setObjectName("downloadAction")
        self._collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._collapse_btn.clicked.connect(self._toggle_expanded)
        head.addWidget(self._collapse_btn)
        root.addLayout(head)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._scroll.setMaximumHeight(190)
        self._holder = QWidget()
        self._list = QVBoxLayout(self._holder)
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(5)
        self._list.addStretch(1)
        self._scroll.setWidget(self._holder)
        root.addWidget(self._scroll)

        self.hide()

    # ------------------------------------------------------------- API
    def start(self, token: int, title: str) -> None:
        old = self._rows.pop(token, None)
        if old is not None:
            old.deleteLater()
        self._retry_actions.pop(token, None)
        row = DownloadRow(token, title, self._holder)
        row.cancel_requested.connect(self.cancel_requested)
        row.retry_requested.connect(self._on_retry)
        row.dismiss_requested.connect(self.remove)
        # Вставляем перед stretch, чтобы строки шли сверху вниз.
        self._list.insertWidget(self._list.count() - 1, row)
        self._rows[token] = row
        self._expanded = True
        self._scroll.show()
        self._collapse_btn.setText("Свернуть")
        self._update_header()
        self.show()

    def progress(self, token: int, done: int, total: int) -> None:
        row = self._rows.get(token)
        if row is not None:
            row.set_progress(done, total)

    def finish(self, token: int, message: str = "Установлено") -> None:
        row = self._rows.get(token)
        if row is None:
            return
        row.finish(message)
        self._update_header()
        self._schedule_remove(token, row, 8000)

    def fail(self, token: int, message: str, retry=None) -> None:
        row = self._rows.get(token)
        if row is None:
            return
        if retry is not None:
            self._retry_actions[token] = retry
        row.fail(message, retryable=retry is not None)
        self._update_header()

    def cancelled(self, token: int) -> None:
        row = self._rows.get(token)
        if row is None:
            return
        row.cancelled()
        self._update_header()
        self._schedule_remove(token, row, 3500)

    def remove(self, token: int) -> None:
        row = self._rows.pop(token, None)
        self._retry_actions.pop(token, None)
        if row is not None:
            self._list.removeWidget(row)
            row.deleteLater()
        self._update_header()

    def active_count(self) -> int:
        return sum(1 for row in self._rows.values() if row._state == "active")

    def is_empty(self) -> bool:
        return not self._rows

    # ------------------------------------------------------- внутреннее
    def _on_retry(self, token: int) -> None:
        action = self._retry_actions.pop(token, None)
        self.remove(token)
        if callable(action):
            action()

    def _schedule_remove(self, token: int, row: DownloadRow, ms: int) -> None:
        def drop() -> None:
            # За это время пользователь мог начать новую загрузку с тем же
            # токеном — удаляем только если строка всё ещё та же.
            if self._rows.get(token) is row:
                self.remove(token)

        QTimer.singleShot(ms, drop)

    def _toggle_expanded(self) -> None:
        self._expanded = not self._expanded
        self._scroll.setVisible(self._expanded)
        self._collapse_btn.setText("Свернуть" if self._expanded else "Развернуть")

    def _update_header(self) -> None:
        total = len(self._rows)
        active = self.active_count()
        failed = sum(1 for row in self._rows.values() if row._state == "failed")
        if active:
            self._count.setText(f"{active} из {total} · идёт загрузка")
        elif failed:
            self._count.setText(f"{failed} · ошибка")
        elif total:
            self._count.setText(f"{total} · готово")
        else:
            self._count.clear()
        self.setVisible(total > 0)
