# -*- coding: utf-8 -*-
"""Installed mods' update discovery and explicit file selection (read only)."""
from __future__ import annotations

from datetime import datetime
from queue import Empty, Queue
from threading import Event, Thread

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton,
                             QScrollArea, QVBoxLayout, QWidget)

from dlmm.core.mod_updates import check_update, group_installed, identity
from dlmm.ui.theme import ACCENT, BORDER, DIM, OK, TEXT
from dlmm.ui.widgets import human_size

_STATUS = {"current": "Актуальный файл", "update": "Обновление файла", "alternatives": "Нужен выбор файла",
           "unavailable": "Файлов нет", "unknown": "Не удалось сравнить"}


def _date(value):
    try:
        return datetime.fromtimestamp(value).strftime("%d.%m.%Y") if value else "дата неизвестна"
    except (ValueError, OverflowError, OSError):
        return "дата неизвестна"


def _check_all(client, entries, out, stop):
    """One request at a time; stop after a network outage rather than hammering API."""
    failures = 0
    try:
        for key, mod in entries:
            if stop.is_set():
                return
            if failures >= 3:
                out.put((key, None, "Проверка пропущена после трёх ошибок API. Повторите позже."))
                continue
            try:
                profile = (client.get_sound_profile(key[1]) if key[0] == "sound"
                           else client.get_mod_profile(key[1]))
                result = check_update(mod, profile)
            except Exception as exc:
                failures += 1
                out.put((key, None, str(exc)[:300]))
            else:
                failures = 0
                out.put((key, result, ""))
    finally:
        out.put(None)


class ModUpdatesPage(QWidget):
    """Checking availability never installs anything. All replacements are selected by the user."""
    update_requested = pyqtSignal(object, object)
    stats_changed = pyqtSignal(object)

    def __init__(self, settings, client, mods, parent=None):
        super().__init__(parent)
        self._settings, self._client, self._mods = settings, client, mods
        self._groups, self._local, self._results, self._errors = {}, [], {}, {}
        self._keys, self._requested = {}, set()
        self._queue, self._stop = Queue(), Event()
        self._worker = None
        self._closing, self._pending, self._invalidated = False, False, False
        self._ever_checked = False
        self._timer = QTimer(self)
        self._timer.setInterval(75)
        self._timer.timeout.connect(self._receive)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        top = QHBoxLayout()
        title = QLabel("Обновления модов")
        title.setStyleSheet("font-size: 23px; font-weight: 700;")
        top.addWidget(title, 1)
        self._refresh = QPushButton("Проверить обновления")
        self._refresh.clicked.connect(self.refresh)
        top.addWidget(self._refresh)
        layout.addLayout(top)
        hint = QLabel("Сравнение файлов с GameBanana. Новые варианты не означают совместимость с игрой. Установка только по вашему выбору.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {DIM};")
        layout.addWidget(hint)
        self._summary = QLabel("Нажмите «Проверить обновления».")
        self._summary.setWordWrap(True)
        layout.addWidget(self._summary)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        self._rows = QVBoxLayout(body)
        self._rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._rows.setContentsMargins(0, 0, 6, 0)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

    def ensure_loaded(self):
        if self._worker is None and (not self._ever_checked or self._invalidated):
            self.refresh()

    def refresh(self):
        """Nonblocking network refresh. Coalesce calls while a scan is running."""
        if self._closing:
            return
        if self._worker is not None:
            self._pending = True
            return
        try:
            self._groups, self._local = group_installed(self._mods.list_installed())
        except Exception as exc:
            self._summary.setText(f"Не удалось прочитать установленные моды: {exc}")
            return
        keys = {key: identity(mod) for key, mod in self._groups.items()}
        self._results = {key: result for key, result in self._results.items() if self._keys.get(key) == keys.get(key) and key in keys}
        self._keys = keys
        self._errors.clear()
        self._requested.clear()
        self._invalidated = False
        self._ever_checked = True
        self._stop = Event()
        self._checked = 0
        if not self._groups:
            self._render()
            return
        self._refresh.setEnabled(False)
        self._worker = Thread(target=_check_all, args=(self._client, tuple(self._groups.items()), self._queue, self._stop), daemon=True)
        self._render()
        self._worker.start()
        self._timer.start()
        self._summary.setText(f"Проверяем 0 из {len(self._groups)}…")

    def _receive(self):
        if self._closing:
            return
        while True:
            try:
                item = self._queue.get_nowait()
            except Empty:
                break
            if item is None:
                self._worker = None
                self._timer.stop()
                self._refresh.setEnabled(True)
                self._render()
                if self._pending:
                    self._pending = False
                    QTimer.singleShot(0, self.refresh)
                break
            if self._invalidated:
                continue
            key, result, error = item
            self._checked += 1
            if result is not None:
                self._results[key] = result
            else:
                self._errors[key] = error
            self._summary.setText(f"Проверяем {self._checked} из {len(self._groups)}…")

    def _render(self):
        while self._rows.count():
            item = self._rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        order = {"update": 0, "alternatives": 1, "unknown": 2, "unavailable": 3, "current": 4}
        confirmed = variants = 0
        for key, mod in sorted(self._groups.items(), key=lambda p: order.get(self._results[p[0]].status, 2) if p[0] in self._results else 2):
            result = self._results.get(key)
            error = self._errors.get(key, "")
            if result and not error and self._worker is None:
                confirmed += result.status == "update"
                variants += result.status == "alternatives"
            card = QFrame()
            card.setObjectName("modUpdateCard")
            card.setStyleSheet(f"QFrame#modUpdateCard {{ border: 1px solid {BORDER}; border-radius: 9px; }}")
            box = QVBoxLayout(card)
            row = QHBoxLayout()
            name = QLabel(mod.mod_name or mod.file_name)
            name.setTextFormat(Qt.TextFormat.PlainText)
            name.setWordWrap(True)
            name.setStyleSheet(f"font-weight: 700; color: {TEXT};")
            row.addWidget(name, 1)
            status = _STATUS[result.status] if result else "Не проверен"
            if error:
                status = "Связь недоступна" if not result else "Прошлая проверка · не удалось обновить"
            label = QLabel(status)
            label.setWordWrap(True)
            label.setStyleSheet(f"color: {ACCENT if result and result.actionable and not error else OK if result and result.status == 'current' and not error else DIM};")
            row.addWidget(label)
            box.addLayout(row)
            if result:
                version = getattr(mod, "source_version", "")
                versions = f" · Установлено: {version or 'версия неизвестна'}, на сайте: {result.record.version or 'не указана'}" if version or result.record.version else ""
                detail = QLabel(result.detail + versions)
                detail.setTextFormat(Qt.TextFormat.PlainText)
                detail.setWordWrap(True)
                box.addWidget(detail)
            if error:
                warning = QLabel(error)
                warning.setTextFormat(Qt.TextFormat.PlainText)
                warning.setWordWrap(True)
                warning.setStyleSheet(f"color: {DIM};")
                box.addWidget(warning)
            if result and result.actionable:
                controls = QHBoxLayout()
                variants_box = QComboBox()
                variants_box.setMinimumWidth(140)
                variants_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                variants_box.setMinimumContentsLength(12)
                variants_box.addItem("Выберите файл…", None)
                for file in result.candidates:
                    variants_box.addItem(f"{file.name} · {human_size(file.size)} · {_date(file.date_added)}", file.file_id)
                if result.status == "update" and len(result.candidates) == 1:
                    variants_box.setCurrentIndex(1)
                allowed = not error and self._worker is None and key not in self._requested
                variants_box.setEnabled(allowed)
                button = QPushButton("Обновить" if result.status == "update" else "Установить вариант")
                button.setEnabled(allowed and variants_box.currentData() is not None)
                variants_box.currentIndexChanged.connect(lambda _, combo=variants_box, btn=button, can=allowed: btn.setEnabled(can and combo.currentData() is not None))
                button.clicked.connect(lambda _, combo=variants_box, btn=button, rec=result.record, k=key: self._request(combo, btn, rec, k))
                controls.addWidget(variants_box, 1)
                controls.addWidget(button)
                box.addLayout(controls)
            self._rows.addWidget(card)
        if self._local:
            info = QLabel(f"Локальные моды без ссылки на GameBanana: {len(self._local)}. Проверить их автоматически нельзя.")
            info.setWordWrap(True)
            self._rows.addWidget(info)
        if not self._groups and not self._local:
            self._rows.addWidget(QLabel("Пока нет установленных модов."))
        self._summary.setText(f"Обновлений: {confirmed} · новых вариантов: {variants} · ошибок связи: {len(self._errors)} · установлено через GameBanana: {len(self._groups)}")
        complete = (self._worker is None and not self._invalidated and not self._errors
                    and len(self._results) == len(self._groups))
        self.stats_changed.emit(confirmed if complete or confirmed else None)

    def invalidate(self):
        """Installed files changed: drop stale actionable results without API traffic."""
        self._invalidated = True
        self._stop.set()
        self._pending = False
        self._results.clear()
        self._errors.clear()
        self._requested.clear()
        self._keys.clear()
        try:
            self._groups, self._local = group_installed(self._mods.list_installed())
        except Exception:
            self._groups, self._local = {}, []
        self._render()
        self._summary.setText("Список установленных модов изменился. Проверьте обновления заново.")

    def _request(self, combo, button, record, key):
        file_id = combo.currentData()
        if file_id is None or key in self._requested or self._closing:
            return
        self._requested.add(key)
        combo.setEnabled(False)
        button.setEnabled(False)
        button.setText("Запрошено")
        self.update_requested.emit(record, int(file_id))

    def shutdown(self):
        # Worker is daemon and communicates only through a plain queue (no Qt
        # references). The current bounded HTTP call may finish after shutdown.
        self._closing = True
        self._timer.stop()
        self._stop.set()
