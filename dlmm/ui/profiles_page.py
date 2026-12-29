# -*- coding: utf-8 -*-
"""Именованные профили модов: снимки текущих переключателей и быстрый выбор."""
from __future__ import annotations

from collections.abc import Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from dlmm.core.profiles import ApplyPlan, ModProfile, ProfileError, ProfileStore
from dlmm.ui.theme import ACCENT, ACCENT_PALE, BG, BORDER, CARD_HOVER, DIM, OK, TEXT


_LIST_STYLE = f"""
QListWidget {{
    background: {BG}; color: {TEXT}; border: 1px solid {BORDER};
    border-radius: 9px; padding: 5px; outline: 0;
}}
QListWidget::item {{ min-height: 24px; padding: 7px; border-radius: 6px; }}
QListWidget::item:hover {{ background: {CARD_HOVER}; }}
QListWidget::item:selected {{
    background: rgba(200, 169, 106, 0.17); color: {ACCENT_PALE};
    border: 1px solid {ACCENT};
}}
"""


class ProfilesPage(QWidget):
    changed = pyqtSignal()

    def __init__(
        self, settings, mods, parent: QWidget | None = None,
        *, can_change: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._settings = settings
        self._mods = mods
        self._store = ProfileStore(mods)
        self._can_change = can_change
        self._profiles: dict[str, ModProfile] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 12)
        root.setSpacing(12)
        title = QLabel("Профили модов")
        title.setObjectName("h2")
        root.addWidget(title)
        caption = QLabel(
            "Сохраняйте готовые наборы переключателей и возвращайтесь к ним одним "
            "действием. Установленные VPK остаются на диске, ничего не удаляется."
        )
        caption.setObjectName("dim")
        caption.setWordWrap(True)
        root.addWidget(caption)

        self._path_label = QLabel()
        self._path_label.setWordWrap(True)
        self._path_label.setTextFormat(Qt.TextFormat.PlainText)
        self._path_label.setObjectName("dim")
        root.addWidget(self._path_label)

        toolbar = QHBoxLayout()
        self._create_btn = QPushButton("Создать из текущих")
        self._create_btn.setObjectName("primary")
        self._create_btn.clicked.connect(self._create)
        self._save_btn = QPushButton("Сохранить текущие настройки")
        self._save_btn.clicked.connect(self._save)
        self._refresh_btn = QPushButton("Обновить")
        self._refresh_btn.clicked.connect(self.refresh)
        toolbar.addWidget(self._create_btn)
        toolbar.addWidget(self._save_btn)
        toolbar.addStretch()
        toolbar.addWidget(self._refresh_btn)
        root.addLayout(toolbar)

        panel = QFrame()
        panel.setObjectName("panel")
        content = QHBoxLayout(panel)
        content.setContentsMargins(14, 14, 14, 14)
        content.setSpacing(14)
        left = QVBoxLayout()
        left_title = QLabel("Мои профили")
        left_title.setObjectName("h2")
        left.addWidget(left_title)
        self._profile_list = QListWidget()
        self._profile_list.setStyleSheet(_LIST_STYLE)
        self._profile_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._profile_list.setMinimumWidth(140)
        self._profile_list.currentItemChanged.connect(self._on_selection)
        left.addWidget(self._profile_list, 1)
        left_buttons = QHBoxLayout()
        self._rename_btn = QPushButton("Переименовать")
        self._rename_btn.clicked.connect(self._rename)
        self._delete_btn = QPushButton("Удалить")
        self._delete_btn.setObjectName("danger")
        self._delete_btn.clicked.connect(self._delete)
        left_buttons.addWidget(self._rename_btn)
        left_buttons.addWidget(self._delete_btn)
        left.addLayout(left_buttons)
        content.addLayout(left, 2)

        right = QVBoxLayout()
        self._name = QLabel()
        self._name.setObjectName("h2")
        self._name.setWordWrap(True)
        self._name.setTextFormat(Qt.TextFormat.PlainText)
        right.addWidget(self._name)
        self._details = QLabel()
        self._details.setObjectName("dim")
        self._details.setWordWrap(True)
        self._details.setTextFormat(Qt.TextFormat.PlainText)
        right.addWidget(self._details)
        self._entries_list = QListWidget()
        self._entries_list.setStyleSheet(_LIST_STYLE)
        self._entries_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._entries_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._entries_list.setWordWrap(True)
        right.addWidget(self._entries_list, 1)
        self._apply_btn = QPushButton("Применить профиль")
        self._apply_btn.setObjectName("primary")
        self._apply_btn.clicked.connect(self._apply)
        right.addWidget(self._apply_btn)
        self._notice = QLabel(
            "После применения новые моды, которых нет в сохранённом профиле, "
            "будут отключены. Если файла не хватает, менеджер сообщит об этом, "
            "но не будет ничего скачивать."
        )
        self._notice.setWordWrap(True)
        self._notice.setObjectName("dim")
        right.addWidget(self._notice)
        content.addLayout(right, 3)
        root.addWidget(panel, 1)

        self._status = QLabel()
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        self._status.setObjectName("dim")
        root.addWidget(self._status)
        self.refresh()

    def set_change_guard(self, guard: Callable[[], bool] | None) -> None:
        self._can_change = guard

    def _guard(self) -> bool:
        return self._can_change is None or bool(self._can_change())

    def _selected(self) -> ModProfile | None:
        item = self._profile_list.currentItem()
        return self._profiles.get(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def _on_selection(self, *_args) -> None:
        profile = self._selected()
        self._entries_list.clear()
        if profile is not None:
            self._name.setText(profile.name)
            self._details.setText(
                f"Включено: {profile.enabled_count} из {len(profile.entries)} · Снимок состояния"
            )
            for entry in profile.entries:
                label = "● Включён" if entry.enabled else "○ Отключён"
                item = QListWidgetItem(f"{label}  ·  {entry.name}")
                item.setToolTip(entry.name)
                item.setForeground(QColor(OK if entry.enabled else DIM))
                self._entries_list.addItem(item)
        else:
            self._name.setText("Профиль не выбран")
            self._details.setText(
                "Создайте первый профиль из уже настроенных модов. "
                "До применения профиля текущие переключатели не изменятся."
            )
        for button in (self._apply_btn, self._save_btn, self._rename_btn, self._delete_btn):
            button.setEnabled(profile is not None)

    def refresh(self, selected_id: str | None = None) -> None:
        # QPushButton.clicked может передать bool; это не ID.
        if not isinstance(selected_id, str):
            selected = self._selected()
            selected_id = selected.profile_id if selected else None
        self._profile_list.blockSignals(True)
        self._profile_list.clear()
        self._profiles.clear()
        try:
            self._path_label.setText(f"Игра: {self._store.scope()}")
            profiles = sorted(self._store.list_profiles(), key=lambda p: p.name.casefold())
            self._profiles = {p.profile_id: p for p in profiles}
            for profile in profiles:
                item = QListWidgetItem(f"{profile.name}  ·  {profile.enabled_count} вкл.")
                item.setData(Qt.ItemDataRole.UserRole, profile.profile_id)
                item.setToolTip(profile.name)
                self._profile_list.addItem(item)
                if selected_id == profile.profile_id:
                    self._profile_list.setCurrentItem(item)
            if self._profile_list.currentRow() < 0 and profiles:
                self._profile_list.setCurrentRow(0)
            self._create_btn.setEnabled(True)
            self._status.setText(
                f"Сохранено профилей: {len(profiles)}."
                if profiles else "Пока нет сохранённых профилей."
            )
        except ProfileError as exc:
            self._path_label.setText(f"Профили: {exc}")
            self._status.setText("Текущие файлы модов не изменены.")
            self._create_btn.setEnabled(False)
        finally:
            self._profile_list.blockSignals(False)
        self._on_selection()

    def _busy_call(self, action):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return action()
        finally:
            QApplication.restoreOverrideCursor()

    def _warn(self, exc: Exception) -> None:
        QMessageBox.warning(self, "Профили модов", str(exc))

    def _create(self) -> None:
        if not self._guard():
            return
        name, ok = QInputDialog.getText(self, "Новый профиль", "Название профиля:")
        if not ok or not self._guard():
            return
        try:
            profile = self._busy_call(lambda: self._store.create(name))
            self.refresh(profile.profile_id)
            self._status.setText(f"Сохранён новый профиль «{profile.name}». Моды не изменялись.")
        except ProfileError as exc:
            self._warn(exc)

    def _save(self) -> None:
        profile = self._selected()
        if profile is None or not self._guard():
            return
        if QMessageBox.question(
            self, "Сохранить текущие настройки",
            f"Заменить сохранённый снимок «{profile.name}» текущим состоянием модов? "
            "Сами моды не изменятся.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes or not self._guard():
            return
        try:
            self._busy_call(lambda: self._store.save_current(profile.profile_id))
            self.refresh(profile.profile_id)
            self._status.setText(f"Снимок «{profile.name}» обновлён.")
        except ProfileError as exc:
            self._warn(exc)

    @staticmethod
    def _plan_message(plan: ApplyPlan) -> str:
        lines = [
            f"Применить «{plan.profile.name}»?",
            f"Будет включено: {plan.enabled}; отключено: {plan.disabled}.",
            f"Переименований файлов VPK: {len(plan.moves)}. Файлы не удаляются.",
        ]
        if plan.outside_profile:
            lines.append(f"Модов вне профиля: {len(plan.outside_profile)}. Они останутся отключёнными.")
        if plan.missing:
            names = [
                f"• {entry.name} ({'вкл.' if entry.enabled else 'выкл.'})"
                for entry in plan.missing
            ]
            lines.append(f"Не найдено модов: {len(names)}. Они не будут скачаны автоматически.")
            lines.extend(names[:10])
            if len(names) > 10:
                lines.append(f"… и ещё {len(names) - 10}.")
        return "\n\n".join(lines[:3]) + (
            "\n\n" + "\n".join(lines[3:]) if len(lines) > 3 else ""
        )

    def _apply(self) -> None:
        profile = self._selected()
        if profile is None or not self._guard():
            return
        try:
            plan = self._busy_call(lambda: self._store.plan_apply(profile.profile_id))
        except ProfileError as exc:
            self._warn(exc)
            return
        if QMessageBox.question(
            self, "Применить профиль", self._plan_message(plan),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes or not self._guard():
            return
        try:
            result = self._busy_call(lambda: self._store.apply(profile.profile_id, expected=plan))
        except ProfileError as exc:
            self._warn(exc)
            # Даже после ошибки обновляем родительский список, чтобы он
            # отражал реальное состояние в случае внешней блокировки отката.
            self.changed.emit()
            return
        self.refresh(profile.profile_id)
        self._status.setText(
            f"Применён «{profile.name}»: включено {result.enabled}, "
            f"отключено {result.disabled}, отсутствует {len(result.missing)}. "
            "Проверьте запуск игры с нужными модами."
        )
        self.changed.emit()

    def _rename(self) -> None:
        profile = self._selected()
        if profile is None:
            return
        name, ok = QInputDialog.getText(self, "Переименовать профиль", "Новое название:",
                                         text=profile.name)
        if not ok:
            return
        try:
            self._store.rename(profile.profile_id, name)
            self.refresh(profile.profile_id)
        except ProfileError as exc:
            self._warn(exc)

    def _delete(self) -> None:
        profile = self._selected()
        if profile is None:
            return
        if QMessageBox.question(
            self, "Удалить профиль",
            f"Удалить только сохранённый профиль «{profile.name}»? "
            "Установленные моды и их переключатели останутся как есть.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self._store.delete(profile.profile_id)
            self.refresh()
        except ProfileError as exc:
            self._warn(exc)

    def shutdown(self) -> None:
        """Все файловые действия синхронны; фоновых задач нет."""
