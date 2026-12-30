# -*- coding: utf-8 -*-
"""Очередь загрузок в одном блоке: ожидающие, активные и история текущего сеанса."""
from __future__ import annotations

import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from dlmm.ui.widgets import human_size


class _ElidedLabel(QLabel):
    """Длинные названия не растягивают окно; полный текст остаётся в подсказке."""

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt API)
        self._full_text = text
        self.setToolTip(text)
        self._elide()

    def text(self) -> str:
        return self._full_text

    def _elide(self) -> None:
        super().setText(self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, max(1, self.contentsRect().width())))

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._elide()


class DownloadRow(QFrame):
    """Строка состояния одной загрузки; токен остаётся тем же в очереди и работе."""

    cancel_requested = pyqtSignal(int)
    retry_requested = pyqtSignal(int)
    dismiss_requested = pyqtSignal(int)

    def __init__(self, token: int, title: str, parent: QWidget | None = None,
                 identity: tuple[str, int] | None = None) -> None:
        super().__init__(parent)
        self.token = token
        self.identity = identity
        self._title = title
        self._last_time = time.monotonic()
        self._last_progress_time = self._last_time
        self._last_done = 0
        self._done = 0
        self._total = 0
        self._expected_size = 0
        self._filename = ""
        self._speed = 0.0
        self._stage = "Подготовка…"
        self._state = "active"
        self._cancelling = False
        self._transferring = False
        self._retryable = False
        self._position = 0
        self.setObjectName("downloadRow")
        self.setProperty("state", "active")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 6, 11, 6)
        layout.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.state_label = QLabel()
        self.state_label.setObjectName("downloadState")
        head.addWidget(self.state_label)
        self.name_label = _ElidedLabel(title)
        self.name_label.setObjectName("downloadName")
        head.addWidget(self.name_label, 1)
        self.action_btn = QPushButton("Отмена")
        self.action_btn.setObjectName("downloadAction")
        self.action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action_btn.clicked.connect(self._on_action)
        head.addWidget(self.action_btn)
        # Повторить и убрать — разные действия. Ошибка не должна быть
        # навсегда закреплена в очереди, если пользователь решил не качать.
        self.dismiss_btn = QPushButton("Убрать")
        self.dismiss_btn.setObjectName("downloadAction")
        self.dismiss_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dismiss_btn.setToolTip("Убрать запись из истории (мод не удаляется)")
        self.dismiss_btn.clicked.connect(lambda: self.dismiss_requested.emit(self.token))
        head.addWidget(self.dismiss_btn)
        layout.addLayout(head)

        self.progress = QProgressBar()
        self.progress.setObjectName("modDownloadProgress")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.progress.setTextVisible(True)
        layout.addWidget(self.progress)

        self.status_label = QLabel("Подготовка…")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setObjectName("downloadStatus")
        self.status_label.setWordWrap(True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        layout.addWidget(self.status_label)
        self._refresh_state()

    def _refresh_state(self) -> None:
        self.setProperty("state", self._state)
        self.style().unpolish(self)
        self.style().polish(self)
        labels = {"active": "В работе", "queued": f"№ {self._position}" if self._position else "Очередь",
                  "done": "Готово", "failed": "Ошибка", "cancelled": "Отменено"}
        self.state_label.setText(labels[self._state])
        self.state_label.setProperty("state", self._state)
        self.state_label.style().unpolish(self.state_label)
        self.state_label.style().polish(self.state_label)
        self.progress.setVisible(self._state == "active")
        status_style = {"done": "downloadOk", "failed": "downloadError"}.get(self._state, "downloadStatus")
        self.status_label.setObjectName(status_style)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        action = ("Отмена" if self._state in ("active", "queued") else
                  "Повторить" if self._state == "failed" and self._retryable else "Убрать")
        self.action_btn.setText(action)
        self.action_btn.setEnabled(not self._cancelling)
        self.action_btn.setAccessibleName(f"{action}: {self._title}")
        self.dismiss_btn.setAccessibleName(f"Убрать ошибку: {self._title}")
        self.dismiss_btn.setVisible(self._state == "failed" and self._retryable)

    def _on_action(self) -> None:
        if self._state in ("active", "queued"):
            if self._cancelling:
                return
            self._cancelling = True
            self.action_btn.setEnabled(False)
            self.status_label.setText("Отмена…")
            self.cancel_requested.emit(self.token)
        elif self._state == "failed" and self._retryable:
            self.retry_requested.emit(self.token)
        else:
            self.dismiss_requested.emit(self.token)

    def queue(self, position: int = 0) -> None:
        self._state = "queued"
        self._position = position
        self._refresh_state()
        self._describe_waiting()

    def _describe_waiting(self) -> None:
        text = f"Ожидает загрузки · позиция {self._position}" if self._position else "Ожидает загрузки"
        if self._expected_size:
            text += " · " + human_size(self._expected_size)
        else:
            text += " · размер уточняется"
        self.status_label.setText(text)

    def start(self, title: str) -> None:
        self.set_details(title)
        self._state = "active"
        self._cancelling = False
        self._retryable = False
        self._last_time = self._last_progress_time = time.monotonic()
        self._last_done = self._done = self._total = 0
        self._speed = 0.0
        self._transferring = False
        self._stage = "Подготовка…"
        self.progress.setRange(0, 0)
        self.status_label.setText(self._stage)
        self._refresh_state()

    def set_details(self, title: str = "", size: int = 0, filename: str = "") -> None:
        if title:
            self._title = title
            self.name_label.setText(title)
        if size > 0:
            self._expected_size = size
        if filename:
            self._filename = filename
        self.name_label.setToolTip(self._title + ("\nФайл: " + self._filename if self._filename else ""))
        self.action_btn.setAccessibleName(f"{self.action_btn.text()}: {self._title}")
        self.dismiss_btn.setAccessibleName(f"Убрать ошибку: {self._title}")
        if self._state == "queued":
            self._describe_waiting()
        elif self._state == "active" and not self._transferring and not self._cancelling:
            self._describe_stage()

    def _describe_stage(self) -> None:
        text = self._stage
        if self._done and self._total:
            text += " · " + human_size(self._done) + " из " + human_size(self._total)
        elif self._expected_size:
            text += " · файл " + human_size(self._expected_size)
        self.status_label.setText(text)

    def stage(self, text: str) -> None:
        if self._state != "active" or self._cancelling:
            return
        self._stage = text
        self._transferring = False
        self._speed = 0
        self._last_time = self._last_progress_time = time.monotonic()
        self._last_done = self._done
        if self._done <= 0 or self._total <= 0:
            self.progress.setRange(0, 0)
        self._describe_stage()

    def set_progress(self, done: int, total: int) -> None:
        if self._state != "active" or self._cancelling:
            return
        done, total = max(0, done), max(0, total)
        self._transferring = True
        now = time.monotonic()
        self._last_progress_time = now
        if done < self._done:  # файл начали скачивать заново
            self._last_time, self._last_done, self._speed = now, done, 0.0
        self._done, self._total = done, total
        if total > 0:
            if self.progress.maximum() == 0:
                self.progress.setRange(0, 100)
            self.progress.setValue(min(100, int(done * 100 / total)))
        elif self.progress.maximum() != 0:
            self.progress.setRange(0, 0)
        dt = now - self._last_time
        if dt >= 0.4:
            self._speed = max(0.0, (done - self._last_done) / dt)
            self._last_time, self._last_done = now, done
        self._describe_transfer()

    def _describe_transfer(self) -> None:
        text = human_size(self._done)
        if self._total:
            text += " из " + human_size(self._total) + f" ({min(100, int(self._done * 100 / self._total))}%)"
        else:
            text += " · общий размер неизвестен"
        if self._speed > 0:
            text += "  ·  " + human_size(self._speed) + "/с"
        elif time.monotonic() - self._last_progress_time >= 2.5:
            text += "  ·  0 Б/с"
        else:
            text += "  ·  расчёт скорости…"
        self.status_label.setText(text)

    def tick(self) -> None:
        if self._state == "active" and self._transferring and not self._cancelling:
            if time.monotonic() - self._last_progress_time >= 2.5:
                self._speed = 0
                self._describe_transfer()

    def finish(self, message: str = "Установлено") -> None:
        self._state = "done"
        self._cancelling = False
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        amount = self._done or self._total
        self.status_label.setText(message + (f" · {human_size(amount)}" if amount else ""))
        self._refresh_state()

    def fail(self, message: str, retryable: bool = True) -> None:
        self._state = "failed"
        self._retryable = retryable
        self._cancelling = False
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status_label.setText(message)
        self._refresh_state()

    def cancelled(self) -> None:
        self._state = "cancelled"
        self._cancelling = False
        self.progress.setRange(0, 100)
        self.status_label.setText("Отменено · можно убрать из списка")
        self._refresh_state()


class DownloadsPanel(QFrame):
    """Рабочая очередь сверху, история снизу; свернуть можно в компактный информер."""

    cancel_requested = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("downloadsPanel")
        self._rows: dict[int, DownloadRow] = {}
        self._expanded = True
        self._retry_actions: dict[int, object] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 8, 14, 8)
        root.setSpacing(5)

        head = QHBoxLayout()
        head.setSpacing(7)
        self._title = QLabel("ЗАГРУЗКИ")
        self._title.setObjectName("downloadsTitle")
        head.addWidget(self._title)
        head.addStretch(1)
        self._clear_btn = QPushButton("Очистить завершённые")
        self._clear_btn.setObjectName("downloadAction")
        self._clear_btn.setToolTip("Убрать историю завершённых и отменённых загрузок (моды не удаляются)")
        self._clear_btn.clicked.connect(self._clear_finished)
        head.addWidget(self._clear_btn)
        self._collapse_btn = QPushButton("Свернуть")
        self._collapse_btn.setObjectName("downloadCollapse")
        self._collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._collapse_btn.clicked.connect(self._toggle_expanded)
        head.addWidget(self._collapse_btn)
        root.addLayout(head)
        self._count = QLabel()
        self._count.setObjectName("downloadsCounts")
        self._count.setWordWrap(True)
        root.addWidget(self._count)

        self._summary = _ElidedLabel()
        self._summary.setObjectName("downloadsLive")
        root.addWidget(self._summary)
        self._summary_detail = QLabel()
        self._summary_detail.setObjectName("downloadsCounts")
        self._summary_detail.setWordWrap(True)
        root.addWidget(self._summary_detail)
        self._summary_progress = QProgressBar()
        self._summary_progress.setObjectName("modDownloadProgress")
        self._summary_progress.setRange(0, 100)
        self._summary_progress.setTextVisible(True)
        root.addWidget(self._summary_progress)
        self._summary_progress.hide()
        self._summary_detail.hide()

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setMaximumHeight(250)
        self._holder = QWidget()
        self._list = QVBoxLayout(self._holder)
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(5)
        self._list.addStretch(1)
        self._scroll.setWidget(self._holder)
        root.addWidget(self._scroll)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self.hide()

    # ------------------------------------------------------------- API
    def _new_row(self, token: int, title: str,
                 identity: tuple[str, int] | None = None) -> DownloadRow:
        row = DownloadRow(token, title, self._holder, identity)
        row.cancel_requested.connect(self.cancel_requested)
        row.retry_requested.connect(self._on_retry)
        row.dismiss_requested.connect(self.remove)
        self._rows[token] = row
        return row

    def _discard_old_failures(self, identity: tuple[str, int] | None, keep: int) -> None:
        if identity is None:
            return
        for token in [t for t, r in self._rows.items()
                      if t != keep and r.identity == identity and r._state == "failed"]:
            self.remove(token)

    def enqueue(self, token: int, title: str, size: int = 0,
                identity: tuple[str, int] | None = None) -> None:
        row = self._rows.get(token)
        if row is not None:
            if row._state in ("active", "queued"):
                return
            self.remove(token)
        # Эту же загрузку могли снова начать не кнопкой Повторить, а из
        # каталога. Токен новый, но (модель, ID) тот же. Старую ошибку
        # заменяем новой попыткой, не трогая одноимённые моды или звуки.
        self._discard_old_failures(identity, token)
        row = self._new_row(token, title, identity)
        row.set_details(size=size)
        row.queue()
        self._reorder()

    def start(self, token: int, title: str) -> None:
        row = self._rows.get(token)
        if row is not None and row._state == "active":
            row.set_details(title)
            self._update_live()
            return
        if row is None:
            row = self._new_row(token, title)
        self._retry_actions.pop(token, None)
        row.start(title)
        self._reorder()
        self._scroll.verticalScrollBar().setValue(0)

    def set_details(self, token: int, title: str = "", size: int = 0, filename: str = "") -> None:
        row = self._rows.get(token)
        if row is not None:
            row.set_details(title, size, filename)
            self._update_live()

    def stage(self, token: int, text: str) -> None:
        row = self._rows.get(token)
        if row is not None:
            row.stage(text)
            self._update_live()

    def progress(self, token: int, done: int, total: int) -> None:
        row = self._rows.get(token)
        if row is not None:
            row.set_progress(done, total)
            self._update_live()

    def finish(self, token: int, message: str = "Установлено") -> None:
        row = self._rows.get(token)
        if row is None:
            return
        row.finish(message)
        self._retry_actions.pop(token, None)
        self._discard_old_failures(row.identity, token)
        self._reorder()

    def fail(self, token: int, message: str, retry=None) -> None:
        row = self._rows.get(token)
        if row is None:
            return
        if retry is not None:
            self._retry_actions[token] = retry
        else:
            self._retry_actions.pop(token, None)
        row.fail(message, retryable=retry is not None)
        self._reorder()

    def cancelled(self, token: int) -> None:
        row = self._rows.get(token)
        if row is None:
            return
        row.cancelled()
        self._reorder()

    def remove(self, token: int) -> None:
        row = self._rows.pop(token, None)
        self._retry_actions.pop(token, None)
        if row is not None:
            self._list.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._reorder()

    def active_count(self) -> int:
        return sum(row._state == "active" for row in self._rows.values())

    def queued_count(self) -> int:
        return sum(row._state == "queued" for row in self._rows.values())

    def is_empty(self) -> bool:
        return not self._rows

    # ------------------------------------------------------- внутреннее
    def _reorder(self) -> None:
        rows = list(self._rows.values())
        active = [r for r in rows if r._state == "active"]
        waiting = [r for r in rows if r._state == "queued"]
        history = [r for r in reversed(rows) if r._state not in ("active", "queued")]
        for position, row in enumerate(waiting, 1):
            if not row._cancelling:
                row.queue(position)
        for row in rows:
            self._list.removeWidget(row)
        for row in active + waiting + history:
            self._list.insertWidget(self._list.count() - 1, row)
            row.show()
        # Дать полосе списка реальную высоту: один мод виден целиком,
        # при длинной очереди показаны несколько строк плюс прокрутка.
        height = sum(90 if row._state == "active" else 66 for row in rows)
        height += max(0, len(rows) - 1) * self._list.spacing()
        self._scroll.setFixedHeight(min(250, max(66, height)))
        self._update_header()
        if active and not self._timer.isActive():
            self._timer.start()
        elif not active:
            self._timer.stop()

    def _on_retry(self, token: int) -> None:
        action = self._retry_actions.pop(token, None)
        self.remove(token)
        if callable(action):
            action()

    def _clear_finished(self) -> None:
        # Ошибки сохраняются отдельно, чтобы не потерять доступное действие «Повторить».
        for token in [t for t, r in self._rows.items() if r._state in ("done", "cancelled")]:
            row = self._rows.pop(token)
            self._retry_actions.pop(token, None)
            self._list.removeWidget(row)
            row.hide()
            row.deleteLater()
        self._reorder()

    def _toggle_expanded(self) -> None:
        self._expanded = not self._expanded
        self._scroll.setVisible(self._expanded)
        self._collapse_btn.setText("Свернуть" if self._expanded else "Развернуть")
        self._update_header()

    def _tick(self) -> None:
        for row in self._rows.values():
            row.tick()
        self._update_live()

    def _update_live(self) -> None:
        # В свёрнутом виде показываем ту же скорость/байты и прогресс, что в активной строке.
        active = [r for r in self._rows.values() if r._state == "active"]
        if active and not self._expanded:
            row = active[0]
            self._summary.setText(row._title)
            self._summary.show()
            self._summary_detail.setText(row.status_label.text())
            self._summary_detail.show()
            self._summary_progress.setRange(0, row.progress.maximum())
            self._summary_progress.setValue(row.progress.value())
            self._summary_progress.show()
        elif not self._expanded and self.queued_count():
            self._summary.setText("В очереди: " + next(r._title for r in self._rows.values() if r._state == "queued"))
            self._summary.show()
            self._summary_detail.hide()
            self._summary_progress.hide()
        else:
            self._summary.hide()
            self._summary_detail.hide()
            self._summary_progress.hide()

    def _update_header(self) -> None:
        counts = {state: sum(r._state == state for r in self._rows.values())
                  for state in ("active", "queued", "done", "failed", "cancelled")}
        parts = [f"В работе: {counts['active']}", f"В очереди: {counts['queued']}"]
        for state, label in (("done", "Готово"), ("failed", "Ошибки"), ("cancelled", "Отменено")):
            if counts[state]:
                parts.append(f"{label}: {counts[state]}")
        self._count.setText("  ·  ".join(parts))
        self._clear_btn.setVisible(bool(counts["done"] or counts["cancelled"]) and self._expanded)
        self.setVisible(bool(self._rows))
        self._scroll.setVisible(self._expanded)
        self._update_live()
