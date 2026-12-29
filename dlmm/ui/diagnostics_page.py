"""Diagnostic dashboard with explicit, reversible per-mod actions."""
from __future__ import annotations

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QLayout, QVBoxLayout, QWidget,
)

from dlmm.core.diagnostics import (
    DiagnosticReport, Issue, ModRef, disable_diagnosed_mod, scan_diagnostics,
)
from dlmm.core.mods import ModError
from dlmm.ui.theme import BG


class _ScanWorker(QThread):
    result = pyqtSignal(object)
    error = pyqtSignal(str)

    def __init__(self, mods, parent=None):
        super().__init__(parent)
        self.mods = mods

    def run(self):
        try:
            result = scan_diagnostics(self.mods, self.isInterruptionRequested)
        except Exception as exc:
            self.error.emit(str(exc))
        else:
            if not self.isInterruptionRequested():
                self.result.emit(result)


def _label(text, style="dim", wrap=True):
    label = QLabel(text)
    label.setObjectName(style)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return label


class DiagnosticsPage(QWidget):
    changed = pyqtSignal()
    repair_requested = pyqtSignal()

    def __init__(self, settings, mods, parent=None, can_change=None):
        super().__init__(parent)
        self.setObjectName("diagnosticsPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"QWidget#diagnosticsPage {{ background: {BG}; }}")
        self._settings = settings
        self._mods = mods
        self._can_change = can_change
        self._worker = None
        self._report = None
        self._actions = []
        self._rescan = False
        self._closing = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 12)
        layout.setSpacing(12)

        heading = QHBoxLayout()
        heading.addWidget(_label("Диагностика модов", "sectionTitle"))
        heading.addStretch()
        self.repair_btn = QPushButton("Починить папку модов")
        self.repair_btn.setObjectName("gold")
        self.repair_btn.clicked.connect(self._repair)
        heading.addWidget(self.repair_btn)
        self.scan_btn = QPushButton("Проверить заново")
        self.scan_btn.setObjectName("primary")
        self.scan_btn.clicked.connect(self.refresh)
        heading.addWidget(self.scan_btn)
        layout.addLayout(heading)
        layout.addWidget(_label("Проверка папки игры, структуры VPK и совпадений ресурсов. "
                                "Она не изменяет файлы и не гарантирует совместимость с патчем."))

        stats = QFrame(objectName="panel")
        row = QHBoxLayout(stats)
        row.setContentsMargins(14, 12, 14, 12)
        self._stats = []
        for title in ("Модов", "Активно (в т.ч. частично)", "Отключено", "VPK проверено"):
            col = QVBoxLayout()
            col.addWidget(_label(title))
            value = _label("—", "h2")
            col.addWidget(value)
            self._stats.append(value)
            row.addLayout(col, 1)
        layout.addWidget(stats)

        self.status = _label("Запустите проверку, чтобы увидеть возможные проблемы.", "accent")
        layout.addWidget(self.status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(scroll, 1)
        content = QWidget()
        content.setObjectName("diagnosticsContent")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        content.setStyleSheet(f"QWidget#diagnosticsContent {{ background: {BG}; }}")
        scroll.setWidget(content)
        self._cards = QVBoxLayout(content)
        self._cards.setContentsMargins(0, 0, 6, 0)
        self._cards.setSpacing(10)
        self._cards.setSizeConstraint(QLayout.SizeConstraint.SetMinAndMaxSize)
        self._cards.addStretch()

    def _clear(self):
        self._actions.clear()
        while self._cards.count() > 1:
            item = self._cards.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()

    def refresh(self):
        if self._closing:
            return
        if self._worker is not None:
            self._rescan = True
            return
        self._report = None
        self._clear()
        for value in self._stats:
            value.setText("—")
        self.scan_btn.setEnabled(False)
        self.repair_btn.setEnabled(False)
        self.status.setText("Читаем индексы VPK…")
        self._worker = worker = _ScanWorker(self._mods, self)
        worker.result.connect(self._show_result)
        worker.error.connect(self._show_error)
        worker.finished.connect(self._finished)
        worker.start()

    def _finished(self):
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()
        if self._closing:
            return
        if self._rescan:
            self._rescan = False
            self.refresh()
        else:
            self.scan_btn.setEnabled(True)
            self.repair_btn.setEnabled(True)
            for btn in self._actions:
                btn.setEnabled(True)

    def _show_error(self, message):
        if not self._closing:
            self.status.setText(f"Проверка не завершена: {message}")

    def _show_result(self, report: DiagnosticReport):
        if self._closing:
            return
        self._report = report
        self._clear()
        for value, text in zip(self._stats, (
            report.installed, report.active, report.disabled,
            f"{report.checked_sets}/{report.total_sets}",
        )):
            value.setText(str(text))
        if report.issues:
            self.status.setText(f"Замечаний: {len(report.issues)}. "
                                "Отключайте конфликтующие моды по одному и проверяйте игру.")
        else:
            self.status.setText("По доступным индексам VPK замечаний нет. "
                                "Совместимость с версией игры не проверена.")
        labels = {"setup": "Настройка игры", "invalid": "Структура файла",
                  "conflict": "Пересечение ресурсов", "unverified": "Требует проверки",
                  "info": "Состояние"}
        order = {"setup": 0, "invalid": 1, "conflict": 2, "unverified": 3, "info": 4}
        for issue in sorted(report.issues, key=lambda x: order.get(x.kind, 9)):
            self._add_issue(issue, labels.get(issue.kind, "Замечание"))

    def _add_issue(self, issue: Issue, category: str):
        card = QFrame(objectName="panel")
        card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        body = QVBoxLayout(card)
        body.setContentsMargins(14, 12, 14, 12)
        body.setSpacing(7)
        body.addWidget(_label(category.upper(), "accent" if issue.kind == "info" else "warn"))
        body.addWidget(_label(issue.title, "h2"))
        body.addWidget(_label(issue.detail))
        states = {"active": "Включён", "mixed": "Частично включён", "disabled": "Отключён"}
        for mod in issue.mods:
            row = QHBoxLayout()
            col = QVBoxLayout()
            col.addWidget(_label(mod.name, "installedName"))
            col.addWidget(_label(states[mod.state] + " · " + ", ".join(mod.bases)))
            row.addLayout(col, 1)
            if mod.active and mod.files:
                button = QPushButton("Отключить мод")
                button.setObjectName("gold")
                button.setToolTip("Выключить все VPK этого мода без удаления файлов")
                button.setEnabled(self._worker is None)
                button.clicked.connect(lambda checked=False, ref=mod: self._disable(ref))
                self._actions.append(button)
                row.addWidget(button)
            body.addLayout(row)
        if issue.resources:
            count = issue.total_resources
            toggle = QPushButton(f"Показать совпадающие пути ({count})")
            toggle.setCheckable(True)
            details = QPlainTextEdit()
            details.setReadOnly(True)
            strings = list(issue.resources)
            if count > len(strings):
                strings.append(f"… и ещё {count - len(strings)} путей")
            details.setPlainText("\n".join(strings))
            details.setMaximumHeight(160)
            details.setVisible(False)
            toggle.toggled.connect(details.setVisible)
            body.addWidget(toggle)
            body.addWidget(details)
        self._cards.insertWidget(self._cards.count() - 1, card)

    def _repair(self):
        if self._worker is None:
            self.repair_requested.emit()

    def _disable(self, ref: ModRef):
        if self._worker is not None or self._report is None:
            return
        if self._can_change is not None and not self._can_change():
            return
        answer = QMessageBox.question(
            self, "Отключить мод",
            f"Выключить «{ref.name}»? Все его файлы сохранятся; "
            "позже мод можно включить на странице установленных.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._can_change is not None and not self._can_change():
            return
        try:
            disable_diagnosed_mod(self._mods, self._report, ref)
        except (ModError, OSError) as exc:
            QMessageBox.warning(self, "Не удалось отключить мод", str(exc))
            self.refresh()
            return
        self.changed.emit()
        self.refresh()

    def shutdown(self):
        self._closing = True
        if self._worker:
            self._worker.requestInterruption()
            self._worker.wait()
