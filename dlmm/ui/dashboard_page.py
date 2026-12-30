# -*- coding: utf-8 -*-
"""Главная DeadlockRU: настоящий каталог, своя статистика и быстрые действия."""
from __future__ import annotations

from dataclasses import asdict, fields
from datetime import datetime
import hashlib
import json
from pathlib import Path
from queue import Empty, Queue
import threading
import time

import requests
from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import (
    QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

from dlmm import __version__
from dlmm.api.gamebanana import ModRecord
from dlmm.config import app_data_dir
from dlmm.ui.theme import ACCENT, ACCENT_DARK, ACCENT_LIGHT, ACCENT_PALE, BG, BORDER, CARD, CARD_A, DIM, SIDEBAR, TEXT
from dlmm.ui.widgets import FlowLayout, human_count


# Подборки основаны на двух реальных серверных сортировках. Мы не знаем,
# какие моды «в тренде» за неделю или совместимы с сегодняшним патчем.
_SORTS = {"popular": "Generic_MostLiked", "new": "Generic_Newest"}
_LIMIT = 12
_CACHE_SCHEMA = 1
_STALE_SECONDS = 300
_MAX_IMAGE_SIZE = 8 * 1024 * 1024
_MAX_IMAGE_CACHE = 48 * 1024 * 1024
_MAX_COVER_WORKERS = 4
_ACTIVE_THREADS: set[threading.Thread] = set()


def _get_snapshot(client, key: str, out: Queue) -> None:
    """Только сетевое чтение в daemon-потоке, никаких виджетов и записи на диск."""
    try:
        raw, total = client.list_mods(page=1, per_page=_LIMIT, sort=_SORTS[key])
        if not isinstance(raw, (list, tuple)) or not isinstance(total, int) or total < 0:
            raise ValueError("Неожиданный формат каталога")
        records = _valid_records(raw)
        if not records and (raw or total):
            raise ValueError("Нет корректных записей в ответе каталога")
        out.put((key, records, None))
    except Exception as exc:  # noqa: BLE001 — ошибка сети, не падение окна
        out.put((key, None, str(exc)))
    finally:
        _ACTIVE_THREADS.discard(threading.current_thread())


def _get_cover(url: str, cache_file: Path | None, out: Queue) -> None:
    """CDN через тот же requests-прокси, что и каталог. Без Qt в рабочем потоке."""
    data = b""
    try:
        if cache_file is not None:
            try:
                if 0 < cache_file.stat().st_size <= _MAX_IMAGE_SIZE:
                    data = cache_file.read_bytes()
            except OSError:
                pass
        if not data:
            with requests.get(url, stream=True, allow_redirects=False, timeout=(5, 8),
                              headers={"User-Agent": f"DeadlockModManager/{__version__}"}) as response:
                if response.status_code != 200 or not response.headers.get("Content-Type", "").lower().startswith("image/"):
                    raise ValueError("Обложка недоступна")
                size = int(response.headers.get("Content-Length", 0) or 0)
                if size > _MAX_IMAGE_SIZE:
                    raise ValueError("Слишком большая обложка")
                buf = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    buf.extend(chunk)
                    if len(buf) > _MAX_IMAGE_SIZE:
                        raise ValueError("Слишком большая обложка")
                data = bytes(buf)
    except (OSError, requests.RequestException, ValueError):
        data = b""
    finally:
        out.put((url, data))
        _ACTIVE_THREADS.discard(threading.current_thread())


def _valid_records(records) -> list[ModRecord]:
    seen: set[int] = set()
    result = []
    for record in records:
        if (not isinstance(record, ModRecord) or not isinstance(record.mod_id, int)
                or record.mod_id <= 0 or record.mod_id in seen
                or not isinstance(record.name, str) or not record.name.strip()
                or not isinstance(record.model, str) or record.model.casefold() != "mod"):
            continue
        seen.add(record.mod_id)
        result.append(record)
        if len(result) >= _LIMIT:
            break
    return result


def _record_from_json(raw) -> ModRecord | None:
    if not isinstance(raw, dict):
        return None
    try:
        data = {}
        allowed = {f.name for f in fields(ModRecord)}
        for name in allowed:
            if name not in raw:
                continue
            value = raw[name]
            if name in {"mod_id", "likes", "views", "comments", "date_added", "date_modified"}:
                if type(value) is not int or value < 0:
                    return None
            elif name == "obsolete":
                if value is not None and type(value) is not bool:
                    return None
            elif name == "tags":
                if not isinstance(value, (tuple, list)) or not all(isinstance(s, str) for s in value):
                    return None
                value = tuple(value)
            elif not isinstance(value, str):
                return None
            data[name] = value
        return ModRecord(**data)
    except (ValueError, TypeError):
        return None


def _stamp(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts > 0 else "—"
    except (ValueError, OverflowError, OSError):
        return "—"


def _day(ts: int) -> str:
    return _stamp(ts).split(" ")[0]


def _trusted_cover(url: str) -> bool:
    parsed = QUrl(url)
    host = parsed.host().lower()
    return (parsed.scheme() == "https" and (host == "gamebanana.com" or host.endswith(".gamebanana.com"))
            and not parsed.userInfo())


def _backdrop_source(pixmap: QPixmap, rect: QRectF) -> QRectF:
    """Заполнение декоративного фона; основной кадр рисуется отдельно целиком."""
    w, h = pixmap.width(), pixmap.height()
    ratio = rect.width() / rect.height()
    return (QRectF((w - h * ratio) / 2, 0, h * ratio, h) if w / h > ratio
            else QRectF(0, (h - w / ratio) / 2, w, w / ratio))


class _Cover(QWidget):
    """Целый кадр на мягком фоне из той же обложки, без потери исходных краёв."""

    image_changed = pyqtSignal()
    clicked = pyqtSignal()

    def __init__(self, height: int = 128, parent=None, *, max_height: int = 240) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._backdrop = QPixmap()
        self._letter = "?"
        self._min_height = height
        self._max_height = max(height, max_height)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Обложка мода")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip("Открыть страницу мода")

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
        else:
            super().keyPressEvent(event)

    def set_record(self, record: ModRecord) -> None:
        self._pixmap = QPixmap()
        self._backdrop = QPixmap()
        self._letter = (record.name.strip()[:1] or "?").upper()
        self.setAccessibleName("Обложка: " + record.name)
        self.update()
        self.image_changed.emit()

    def set_pixmap(self, pixmap: QPixmap) -> None:
        self._pixmap = pixmap
        # Уменьшенная копия даёт мягкий, тяжело различимый фон почти бесплатно.
        self._backdrop = pixmap.scaled(QSize(32, 24), Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
        self.update()
        self.image_changed.emit()

    def height_for_width(self, width: int) -> int:
        return max(self._min_height, min(self._max_height, round(width * 9 / 16)))

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        # Обычный видеокадр 16:9 не превращается в узкую полосу при широком окне.
        height = self.height_for_width(self.width())
        if self.height() != height:
            self.setFixedHeight(height)

    def _image_rect(self) -> QRectF:
        """Аналог object-fit: contain. Все четыре края исходника остаются видны."""
        # Небольшой внутренний отступ также сохраняет углы целого кадра.
        frame = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        if self._pixmap.isNull() or frame.width() <= 0 or frame.height() <= 0:
            return QRectF()
        w, h = self._pixmap.width(), self._pixmap.height()
        scale = min(frame.width() / w, frame.height() / h)
        width, height = w * scale, h * scale
        return QRectF(frame.center().x() - width / 2, frame.center().y() - height / 2,
                      width, height)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 9.0, 9.0)
        p.fillPath(path, QColor(CARD_A))
        if not self._backdrop.isNull() and rect.width() > 0 and rect.height() > 0:
            p.save()
            p.setClipPath(path)
            p.setOpacity(0.33)
            p.drawPixmap(rect, self._backdrop, _backdrop_source(self._backdrop, rect))
            p.restore()
        target = self._image_rect()
        if not target.isEmpty():
            p.drawPixmap(target, self._pixmap, QRectF(self._pixmap.rect()))
        else:
            p.setPen(QColor(ACCENT))
            font = p.font()
            font.setBold(True)
            font.setPixelSize(42 if self.height() >= 180 else 30)
            p.setFont(font)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._letter)
        p.end()


class _Text(QLabel):
    """Подписи стороннего каталога всегда читаются как текст, не HTML."""

    def __init__(self, text: str = "", name: str = "dashboardDim", wrap: bool = True, parent=None) -> None:
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setObjectName(name)
        self.setWordWrap(wrap)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)

    def full(self, text: str) -> None:
        self.setText(text)
        self.setToolTip(text)


class _Stat(QFrame):
    def __init__(self, title: str, hint: str, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("dashboardStat")
        box = QHBoxLayout(self)
        box.setContentsMargins(13, 11, 12, 11)
        box.setSpacing(10)
        self.value = _Text("—", "dashboardValue", False)
        self.value.setAccessibleName(title)
        self.value.setMinimumWidth(42)
        self.value.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        box.addWidget(self.value)
        info = QVBoxLayout()
        info.setSpacing(2)
        info.addWidget(_Text(title, "dashboardStatTitle"))
        self.hint = _Text(hint)
        info.addWidget(self.hint)
        box.addLayout(info, 1)

    def update_value(self, value: int | None, hint: str | None = None) -> None:
        self.value.setText("—" if value is None else str(value))
        if hint is not None:
            self.hint.setText(hint)


class _DashCard(QFrame):
    install_requested = pyqtSignal(object)
    details_requested = pyqtSignal(object)

    def __init__(self, record: ModRecord, parent=None) -> None:
        super().__init__(parent)
        self.record = record
        self.setObjectName("dashboardCard")
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 9)
        root.setSpacing(5)
        self.cover = _Cover(112, max_height=165)
        self.cover.set_record(record)
        self.cover.clicked.connect(lambda: self.details_requested.emit(self.record))
        root.addWidget(self.cover)
        name = _Text(record.name, "dashboardCardName")
        name.setFixedHeight(36)
        name.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        name.setToolTip(record.name)
        root.addWidget(name)
        info = _Text(" · ".join([record.category or "Мод", record.author or "Автор неизвестен"]), wrap=False)
        info.setFixedHeight(18)
        info.setToolTip(info.text())
        root.addWidget(info)
        row = QHBoxLayout()
        row.setSpacing(5)
        self.metrics = _Text(f"{human_count(record.likes)} лайков", "dashboardMetric", False)
        self.metrics.setToolTip(f"Лайки: {record.likes} · добавлен {_day(record.date_added)} на GameBanana")
        if record.obsolete is True:
            self.metrics.full("Устарел")
            self.metrics.setToolTip("Устаревший по данным GameBanana; проверьте совместимость")
            self.metrics.setObjectName("warn")
        root.addWidget(self.metrics)
        self.action = QPushButton("Установить")
        self.action.setObjectName("dashboardCardAction")
        self.action.setAccessibleName("Установить мод: " + record.name)
        self.action.clicked.connect(lambda: self.install_requested.emit(record))
        row.addWidget(self.action, 1)
        root.addLayout(row)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def set_card_width(self, width: int) -> None:
        self.setFixedWidth(width)
        self.cover.setFixedHeight(self.cover.height_for_width(width - 18))
        self.layout().activate()
        self.setFixedHeight(self.layout().sizeHint().height())

    def set_installed(self, installed: bool) -> None:
        self.action.setText("Установлен" if installed else "Установить")
        self.action.setEnabled(not installed)
        self.action.setAccessibleName(self.action.text() + ": " + self.record.name)


class _Featured(QFrame):
    """Витрина: мягкий широкоформатный фон, отдельный целый кадр и крупный CTA."""

    install_requested = pyqtSignal(object)
    details_requested = pyqtSignal(object)
    catalog_requested = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.record: ModRecord | None = None
        self._compact: bool | None = None
        self.setObjectName("dashboardFeatured")
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 19, 18)
        root.setSpacing(0)
        self.body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.body.setSpacing(20)
        self.text = QWidget()
        col = QVBoxLayout(self.text)
        col.setContentsMargins(2, 4, 0, 4)
        col.setSpacing(8)
        col.addStretch(1)
        self.overline = _Text("ИЗ КАТАЛОГА  /  РЕКОМЕНДУЕМ", "dashboardHeroKicker", False)
        col.addWidget(self.overline)
        self.name = _Text("Подборка загружается…", "dashboardFeaturedName")
        self.name.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        col.addWidget(self.name)
        self.meta = _Text("GameBanana · настоящие моды из каталога", "dashboardHeroMeta")
        col.addWidget(self.meta)
        self.metrics = _Text("", "dashboardHeroMetrics", False)
        col.addWidget(self.metrics)
        self.metrics.hide()
        self.blurb = _Text("Подборка по популярности на GameBanana. Совместимость с версией игры проверяйте перед установкой.")
        col.addWidget(self.blurb)
        col.addSpacing(6)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.action = QPushButton("Открыть каталог")
        self.action.setObjectName("dashboardHeroAction")
        self.action.clicked.connect(self._activate)
        actions.addWidget(self.action, 1)
        self.catalog = QPushButton("В каталог →")
        self.catalog.setObjectName("dashboardHeroCatalog")
        self.catalog.clicked.connect(self.catalog_requested.emit)
        actions.addWidget(self.catalog)
        self.catalog.hide()
        col.addLayout(actions)
        col.addStretch(1)
        self.body.addWidget(self.text, 4)
        self.cover = _Cover(194, max_height=340)
        self.cover.image_changed.connect(self.update)
        self.cover.clicked.connect(self._details)
        self.cover.hide()
        self.body.addWidget(self.cover, 6)
        root.addLayout(self.body)

    def set_compact(self, compact: bool) -> None:
        # В узком окне изображение и описание помещаются почти в один экран.
        if self._compact == compact:
            return
        self._compact = compact
        self.cover._min_height = 168 if compact else 194
        self.cover._max_height = 220 if compact else 340
        self.cover.setFixedHeight(self.cover.height_for_width(self.cover.width()))
        self.name.setStyleSheet("font-size: 23px;" if compact else "")
        self.text.layout().setSpacing(6 if compact else 8)
        self.layout().setContentsMargins(15, 13, 15, 13) if compact else self.layout().setContentsMargins(22, 18, 19, 18)
        # В узком окне обложка первой, описание непосредственно под ней.
        self.body.setDirection(QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        first = self.cover if compact else self.text
        if self.body.itemAt(0).widget() is not first:
            self.body.removeWidget(first)
            self.body.insertWidget(0, first, 6 if compact else 4)
        self.body.setStretchFactor(self.cover, 6)
        self.body.setStretchFactor(self.text, 4)
        self.body.setSpacing(11 if compact else 20)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        # Фоновый кадр размывается только как декоративный слой. Передний кадр
        # всегда прорисовывает _Cover без crop и без растягивания.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        outline = QPainterPath()
        outline.addRoundedRect(rect, 14, 14)
        painter.setClipPath(outline)
        base = QLinearGradient(rect.topLeft(), rect.bottomRight())
        base.setColorAt(0, QColor("#202923"))
        base.setColorAt(0.5, QColor(CARD_A))
        base.setColorAt(1, QColor("#101613"))
        painter.fillPath(outline, base)
        if self.record and not self.cover._backdrop.isNull():
            painter.save()
            painter.setOpacity(0.42)
            painter.drawPixmap(rect, self.cover._backdrop, _backdrop_source(self.cover._backdrop, rect))
            painter.restore()
            shade = QLinearGradient(rect.topLeft(), rect.topRight())
            shade.setColorAt(0, QColor(9, 14, 12, 222))
            shade.setColorAt(0.45, QColor(9, 14, 12, 187))
            shade.setColorAt(1, QColor(9, 14, 12, 76))
            painter.fillRect(rect, shade)
        painter.setClipping(False)
        painter.setPen(QPen(QColor(ACCENT_DARK), 1.0))
        painter.drawPath(outline)
        painter.end()

    def _activate(self) -> None:
        if self.record is None:
            self.catalog_requested.emit()
        else:
            self.install_requested.emit(self.record)

    def mouseReleaseEvent(self, event):
        if self.record is not None and event.button() == Qt.MouseButton.LeftButton:
            self._details()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def _details(self) -> None:
        if self.record is not None:
            self.details_requested.emit(self.record)

    def show_record(self, record: ModRecord | None, message: str = "Нет доступной рекомендации") -> None:
        self.record = record
        if record is None:
            self.cover.hide()
            self.catalog.hide()
            self.metrics.hide()
            self.name.full(message)
            self.meta.full("Подборка по данным GameBanana")
            self.blurb.full("Откройте каталог, чтобы найти моды, звуки и оформление игры.")
            self.action.setText("Открыть каталог")
            self.action.setEnabled(True)
            self.action.setAccessibleName("Открыть каталог модов")
            self.update()
            return
        self.cover.show()
        self.catalog.show()
        self.cover.set_record(record)
        self.name.full(record.name)
        self.meta.full(f"{record.category or 'Мод'}  ·  Автор: {record.author or 'неизвестен'}")
        self.metrics.full(f"{human_count(record.likes)} лайков  ·  {human_count(record.views)} просмотров")
        self.metrics.show()
        self.action.setText("Установить мод")
        self.action.setEnabled(True)
        self.action.setAccessibleName("Установить мод: " + record.name)
        self.update()

    def set_installed(self, installed: bool) -> None:
        if self.record is not None:
            self.action.setText("Установлен" if installed else "Установить мод")
            self.action.setEnabled(not installed)
            self.action.setAccessibleName(self.action.text() + ": " + self.record.name)


class _Rail(QScrollArea):
    """Обычное колесо прокручивает страницу; горизонтальный жест — полку."""

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt API)
        dx = event.pixelDelta().x() or event.angleDelta().x()
        if not dx and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            dx = event.pixelDelta().y() or event.angleDelta().y()
        if dx:
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - dx)
            event.accept()
        else:
            event.ignore()


class _Section(QWidget):
    """Одна горизонтальная полка: листается кнопками, скроллбаром и клавиатурой."""

    catalog_requested = pyqtSignal()

    def __init__(self, title: str, description: str, parent=None) -> None:
        super().__init__(parent)
        self.cards: list[_DashCard] = []
        self._cols = 0
        self._card_width = 220
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(7)
        head.addWidget(_Text(title, "dashboardSection", False), 1)
        self.prev_btn = QPushButton("‹")
        self.next_btn = QPushButton("›")
        for button, label in ((self.prev_btn, "Предыдущие моды"), (self.next_btn, "Следующие моды")):
            button.setObjectName("dashboardRailArrow")
            button.setAccessibleName(label + ": " + title)
            button.setToolTip(label)
            button.setFixedSize(32, 30)
            head.addWidget(button)
        self.prev_btn.clicked.connect(lambda: self._scroll_by(-1))
        self.next_btn.clicked.connect(lambda: self._scroll_by(1))
        self.catalog_btn = QPushButton("Весь каталог →")
        self.catalog_btn.setObjectName("dashboardRailLink")
        self.catalog_btn.clicked.connect(self.catalog_requested.emit)
        head.addWidget(self.catalog_btn)
        root.addLayout(head)
        detail = QHBoxLayout()
        detail.setSpacing(10)
        detail.addWidget(_Text(description, "dashboardStatus"), 2)
        self.status = _Text("Получаем каталог…", "dashboardStatus")
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        detail.addWidget(self.status, 3)
        root.addLayout(detail)
        self.rail = _Rail()
        self.rail.setObjectName("dashboardRail")
        self.rail.setWidgetResizable(False)
        self.rail.setFrameShape(QFrame.Shape.NoFrame)
        self.rail.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.host = QWidget()
        self.grid = QHBoxLayout(self.host)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(10)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.rail.setWidget(self.host)
        bar = self.rail.horizontalScrollBar()
        bar.valueChanged.connect(self._update_arrows)
        bar.rangeChanged.connect(self._update_arrows)
        self._layout_signature = None
        root.addWidget(self.rail)
        self._update_arrows()

    def clear_cards(self) -> None:
        self._layout_signature = None
        while self.grid.count():
            self.grid.takeAt(0)
        for card in self.cards:
            card.hide()
            card.deleteLater()
        self.cards.clear()

    def layout_cards(self, width: int) -> None:
        signature = (width, tuple(id(card) for card in self.cards))
        if signature == self._layout_signature:
            self._update_arrows()
            return
        self._layout_signature = signature
        old_offset = self.rail.horizontalScrollBar().value()
        self._cols = max(1, min(6, (width + 10) // 218))
        self._card_width = max(164, (width - (self._cols - 1) * 10) // self._cols)
        # Полка всегда остаётся в один ряд, независимо от ширины окна.
        while self.grid.count():
            self.grid.takeAt(0)
        for card in self.cards:
            card.set_card_width(self._card_width)
            self.grid.addWidget(card, 0, Qt.AlignmentFlag.AlignTop)
            card.show()
        total_width = sum(card.width() for card in self.cards) + max(0, len(self.cards) - 1) * 10
        height = max((card.height() for card in self.cards), default=0)
        self.host.setFixedSize(total_width, height)
        overflow = total_width > width
        self.rail.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn if overflow
                                               else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.rail.setFixedHeight(height + (self.rail.horizontalScrollBar().sizeHint().height() + 3 if overflow else 0))
        self.rail.setVisible(bool(self.cards))
        bar = self.rail.horizontalScrollBar()
        bar.setValue(min(old_offset, bar.maximum()))
        self._update_arrows()

    def _scroll_by(self, direction: int) -> None:
        bar = self.rail.horizontalScrollBar()
        target = max(0, min(bar.maximum(), bar.value() + direction * (self._card_width + 10) * max(1, self._cols - 1)))
        # Immediate movement avoids a race with responsive layout during resize.
        bar.setValue(target)

    def _update_arrows(self, *_args) -> None:
        if not hasattr(self, "rail"):
            return
        bar = self.rail.horizontalScrollBar()
        self.prev_btn.setEnabled(bool(self.cards) and bar.value() > bar.minimum())
        self.next_btn.setEnabled(bool(self.cards) and bar.value() < bar.maximum())


class DashboardPage(QWidget):
    """Отдельная главная страница, не управляющая установкой напрямую."""

    catalog_requested = pyqtSignal()
    install_requested = pyqtSignal(object)
    details_requested = pyqtSignal(object)
    profiles_requested = pyqtSignal()
    updates_requested = pyqtSignal()
    diagnostics_requested = pyqtSignal()

    def __init__(self, settings, client, mods, parent=None) -> None:
        super().__init__(parent)
        self._settings, self._client, self._mods = settings, client, mods
        self._closing = False
        self._allow_network = False
        self._pending: set[str] = set()
        self._results: Queue = Queue()
        self._records: dict[str, list[ModRecord]] = {k: [] for k in _SORTS}
        self._timestamps = {k: 0.0 for k in _SORTS}
        self._errors: dict[str, str] = {}
        self._last_fetch: float | None = None
        self._installed: set[tuple[str, int]] = set()
        self._pixmaps: dict[str, QPixmap] = {}
        self._cover_jobs: set[str] = set()
        self._cover_queue: list[str] = []
        self._cover_results: Queue = Queue()
        self._cover_urls: dict[str, list[_Cover]] = {}
        self._image_failed: set[str] = set()
        scope = f"{getattr(client, 'base_url', '')}|{getattr(client, 'game_id', '')}"
        self._cache_scope = hashlib.sha256(scope.encode()).hexdigest()
        self._cache_path: Path | None = None
        self._image_cache_dir: Path | None = None
        try:
            data_dir = app_data_dir() / "cache"
            data_dir.mkdir(parents=True, exist_ok=True)
            self._cache_path = data_dir / "dashboard-catalog.json"
            images = data_dir / "dashboard-covers-v1"
            images.mkdir(parents=True, exist_ok=True)
            self._image_cache_dir = images
        except OSError:
            pass  # приложение работает без дискового кэша

        self._poll = QTimer(self)
        self._poll.setInterval(40)
        self._poll.timeout.connect(self._collect_results)
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._layout_sections)
        self._stats_cols = 0
        self._build_ui()
        self._load_cache()
        self.refresh_stats()
        self._render()

    def _build_ui(self) -> None:
        self.setObjectName("dashboardPage")
        self.setStyleSheet(_style())
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.viewport().installEventFilter(self)
        self._content = QWidget()
        self._body = QVBoxLayout(self._content)
        self._body.setContentsMargins(22, 14, 22, 18)
        self._body.setSpacing(15)
        self._scroll.setWidget(self._content)
        root.addWidget(self._scroll)

        title_row = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(4)
        titles.addWidget(_Text("ГЛАВНАЯ", "dashboardTitle", False))
        titles.addWidget(_Text("DEADLOCKRU  /  МОДЫ И СБОРКИ", "dashboardOverline", False))
        title_row.addLayout(titles, 1)
        self._refresh_btn = QPushButton("Обновить")
        self._refresh_btn.clicked.connect(self.refresh)
        title_row.addWidget(self._refresh_btn)
        catalog = QPushButton("В каталог →")
        catalog.setObjectName("gold")
        catalog.clicked.connect(self.catalog_requested.emit)
        title_row.addWidget(catalog)
        self._body.addLayout(title_row)
        self._featured = _Featured()
        self._featured.install_requested.connect(self.install_requested.emit)
        self._featured.details_requested.connect(self.details_requested.emit)
        self._featured.catalog_requested.connect(self.catalog_requested.emit)
        self._body.addWidget(self._featured)

        self._stats_host = QWidget()
        self._stats_grid = QGridLayout(self._stats_host)
        self._stats_grid.setContentsMargins(0, 0, 0, 0)
        self._stats_grid.setSpacing(8)
        self._stats = [
            _Stat("Установлено", "Модов в коллекции"),
            _Stat("Активно", "Готовы к игре"),
            _Stat("Загрузки", "В работе и очереди"),
            _Stat("Обновления", "Не проверено"),
        ]
        self._body.addWidget(self._stats_host)
        quick = FlowLayout(h_spacing=8, v_spacing=6)
        for label, signal in [("Профили сборок", self.profiles_requested),
                              ("Обновления модов", self.updates_requested),
                              ("Диагностика VPK", self.diagnostics_requested)]:
            button = QPushButton(label + "  →")
            button.setObjectName("dashboardQuick")
            button.clicked.connect(signal.emit)
            quick.addWidget(button)
        self._body.addLayout(quick)

        self._sections = {
            "popular": _Section("Популярное", "GameBanana · больше всего лайков"),
            "new": _Section("Новинки", "GameBanana · последние добавленные"),
        }
        for section in self._sections.values():
            section.catalog_requested.connect(self.catalog_requested.emit)
            self._body.addWidget(section)
        self._body.addStretch(1)

    def _load_cache(self) -> None:
        if self._cache_path is None:
            return
        try:
            if self._cache_path.stat().st_size > 512 * 1024:
                return
            data = json.loads(self._cache_path.read_text(encoding="utf-8"))
            if data.get("schema") != _CACHE_SCHEMA or data.get("scope") != self._cache_scope:
                return
            for key in _SORTS:
                payload = data.get(key, {})
                ts = float(payload.get("time", 0))
                if not 0 < ts <= time.time() + 60:
                    continue
                raw = payload.get("records", [])
                if not isinstance(raw, list):
                    continue
                records = _valid_records(_record_from_json(item) for item in raw)
                if records:
                    self._records[key] = records
                    self._timestamps[key] = ts
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save_cache(self) -> None:
        if self._cache_path is None:
            return
        tmp = self._cache_path.with_suffix(".tmp")
        try:
            data = {"schema": _CACHE_SCHEMA, "scope": self._cache_scope}
            data.update({key: {"time": self._timestamps[key], "records": [asdict(r) for r in self._records[key]]}
                         for key in _SORTS if self._records[key]})
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._cache_path)
        except (OSError, ValueError, TypeError):
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    def refresh(self) -> None:
        if self._closing or self._pending:
            return
        self._last_fetch = time.monotonic()
        self._allow_network = True
        self._errors.clear()
        self._pending = set(_SORTS)
        self._refresh_btn.setEnabled(False)
        self._refresh_btn.setText("Загрузка…")
        self._image_failed.clear()
        # Старые карточки не исчезают при обновлении.
        if self._featured.record is None:
            self._featured.show_record(None, "Подбираем моды…")
        self._describe_sections()
        self._cover_urls.clear()
        if self._featured.record:
            self._watch_cover(self._featured.record, self._featured.cover)
        for section in self._sections.values():
            for card in section.cards:
                self._watch_cover(card.record, card.cover)
        for key in _SORTS:
            job = threading.Thread(target=_get_snapshot, args=(self._client, key, self._results), daemon=True)
            _ACTIVE_THREADS.add(job)
            job.start()
        self._poll.start()

    def _collect_results(self) -> None:
        if self._closing:
            return
        changed = False
        received = False
        while True:
            try:
                key, records, error = self._results.get_nowait()
            except Empty:
                break
            if key not in self._pending:
                continue
            self._pending.remove(key)
            received = True
            if error or (not records and self._records[key]):
                # Пустая/сломанная выгрузка не уничтожает предыдущий удачный снимок.
                self._errors[key] = error or "Пустой ответ GameBanana"
            else:
                self._records[key] = records or []
                self._timestamps[key] = time.time()
                changed = True
        if changed:
            self._save_cache()
            self._render()
        elif received:
            self._describe_sections()
        if not self._pending and received:
            self._refresh_btn.setEnabled(True)
            self._refresh_btn.setText("Обновить")
            if not self._featured.record:
                self._featured.show_record(None, "Рекомендации сейчас недоступны" if self._errors else "Нет доступной рекомендации")
        self._collect_covers()
        if not self._pending and not self._cover_jobs and not self._cover_queue:
            self._poll.stop()

    def _describe_sections(self) -> None:
        for key, section in self._sections.items():
            cached = bool(self._records[key])
            stamp = _stamp(self._timestamps[key])
            if key in self._errors:
                msg = (f"Не удалось обновить · сохранённые данные от {stamp}" if cached
                       else "Каталог недоступен. Попробуйте обновить позже.")
            elif key in self._pending:
                msg = f"Обновляем · сохранённые данные от {stamp}" if cached else "Загружаем данные GameBanana…"
            elif cached:
                msg = f"Сохранённые данные от {stamp}" if self._last_fetch is None else f"Снимок каталога: {stamp}"
            elif self._timestamps[key]:
                msg = "Нет записей в каталоге"
            else:
                msg = "Каталог пока не загружен"
            section.status.full(msg)
            if key in self._errors:
                section.status.setToolTip(self._errors[key])
            if self._records[key] and not section.cards and key not in self._errors and key not in self._pending:
                section.status.setText("Эти моды уже показаны в подборках выше")
        if self._featured.record:
            source = "popular" if self._featured.record in self._records["popular"] else "new"
            source_text = ("Подборка по лайкам на GameBanana" if source == "popular"
                           else "Подборка из недавно добавленных модов на GameBanana")
            if source in self._errors or source in self._pending or self._last_fetch is None:
                source_text += f" · сохранено {_stamp(self._timestamps[source])}"
            self._featured.blurb.full(source_text + ". Совместимость с версией игры проверяйте перед установкой.")

    @staticmethod
    def _key(record: ModRecord) -> tuple[str, int]:
        return record.model.casefold(), record.mod_id

    def _recommendation(self) -> ModRecord | None:
        candidates = [r for r in self._records["popular"] if r.obsolete is not True]
        if not candidates:
            candidates = [r for r in self._records["new"] if r.obsolete is not True]
        if not candidates:
            return None
        return next((r for r in candidates if self._key(r) not in self._installed and _trusted_cover(r.preview_url)),
                    next((r for r in candidates if self._key(r) not in self._installed), candidates[0]))

    def _render(self) -> None:
        if self._closing:
            return
        self._cover_urls.clear()
        selected = self._recommendation()
        if selected:
            self._featured.show_record(selected)
            self._featured.set_installed(self._key(selected) in self._installed)
            self._watch_cover(selected, self._featured.cover)
        else:
            self._featured.show_record(None, "Подбираем моды…" if self._pending else "Нет доступной рекомендации")
        used = {selected.mod_id} if selected else set()
        for key, section in self._sections.items():
            section.clear_cards()
            # Не показывать один мод дважды на главной, не менять порядок сервера.
            for record in self._records[key]:
                if record.mod_id in used:
                    continue
                card = _DashCard(record, section.host)
                card.install_requested.connect(self.install_requested.emit)
                card.details_requested.connect(self.details_requested.emit)
                card.set_installed(self._key(record) in self._installed)
                section.cards.append(card)
                self._watch_cover(record, card.cover)
                used.add(record.mod_id)
                if len(section.cards) == 6:
                    break
        self._describe_sections()
        self._layout_sections()

    def refresh_stats(self, queue_count: int = 0, updates_count: int | None = None) -> None:
        try:
            installed = self._mods.list_installed()
            vanilla = getattr(self._mods, "is_vanilla_active", lambda: False)()
            self._installed = {(m.model.casefold(), m.mod_id) for m in installed if m.mod_id is not None}
            self._stats[0].update_value(None if vanilla and not installed else len(installed),
                                        "Моды сохранены отдельно" if vanilla else "Модов в коллекции")
            self._stats[1].update_value(0 if vanilla else sum(m.enabled for m in installed),
                                        "Игра без модов" if vanilla else "Включено")
        except (OSError, RuntimeError, TypeError, AttributeError):
            self._stats[0].update_value(None, "Недоступно")
            self._stats[1].update_value(None, "Недоступно")
        self._stats[2].update_value(max(0, queue_count))
        self._stats[3].update_value(None if updates_count is None else max(0, updates_count),
                                    "Не проверено" if updates_count is None else "Доступно к установке")
        for section in self._sections.values():
            for card in section.cards:
                card.set_installed(self._key(card.record) in self._installed)
        if self._featured.record:
            self._featured.set_installed(self._key(self._featured.record) in self._installed)

    def _layout_sections(self) -> None:
        if not hasattr(self, "_scroll"):
            return
        width = max(1, self._scroll.viewport().width() - 44)
        stat_cols = 4 if width >= 700 else 2
        for col in range(max(self._stats_cols, stat_cols)):
            self._stats_grid.setColumnStretch(col, 1 if col < stat_cols else 0)
        self._stats_cols = stat_cols
        while self._stats_grid.count():
            self._stats_grid.takeAt(0)
        for i, widget in enumerate(self._stats):
            self._stats_grid.addWidget(widget, i // stat_cols, i % stat_cols)
        self._featured.set_compact(width < 690)
        for section in self._sections.values():
            section.layout_cards(width)

    def eventFilter(self, obj, event):  # noqa: N802 (Qt API)
        if hasattr(self, "_scroll") and obj is self._scroll.viewport() and event.type() == QEvent.Type.Resize:
            self._layout_timer.start(0)
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        if getattr(self, "_preserve_next_show", False):
            self._preserve_next_show = False
            return
        if self._last_fetch is None or time.monotonic() - self._last_fetch >= _STALE_SECONDS:
            self.refresh()

    # ------------------------------------------------------- обложки
    def _image_cache_file(self, url: str) -> Path | None:
        if self._image_cache_dir is None:
            return None
        return self._image_cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".img")

    def _watch_cover(self, record: ModRecord, cover: _Cover) -> None:
        url = record.preview_url
        if not _trusted_cover(url) or not self._allow_network:
            return
        if url in self._pixmaps:
            cover.set_pixmap(self._pixmaps[url])
            return
        self._cover_urls.setdefault(url, []).append(cover)
        if url in self._image_failed or url in self._cover_jobs or url in self._cover_queue:
            return
        self._cover_queue.append(url)
        self._pump_covers()

    def _pump_covers(self) -> None:
        while not self._closing and self._cover_queue and len(self._cover_jobs) < _MAX_COVER_WORKERS:
            url = self._cover_queue.pop(0)
            if url not in self._cover_urls:
                continue
            self._cover_jobs.add(url)
            worker = threading.Thread(target=_get_cover,
                                      args=(url, self._image_cache_file(url), self._cover_results), daemon=True)
            _ACTIVE_THREADS.add(worker)
            worker.start()
        if self._cover_jobs and not self._poll.isActive():
            self._poll.start()

    def _save_cover(self, url: str, data: bytes) -> None:
        cache_file = self._image_cache_file(url)
        if cache_file is None:
            return
        try:
            if cache_file.exists():
                return
            tmp = cache_file.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(cache_file)
            entries = sorted((p.stat().st_mtime, p.stat().st_size, p)
                             for p in cache_file.parent.glob("*.img"))
            total = sum(size for _, size, _ in entries)
            for _, size, path in entries:
                if total <= _MAX_IMAGE_CACHE:
                    break
                path.unlink()
                total -= size
        except OSError:
            pass

    def _collect_covers(self) -> None:
        while not self._closing:
            try:
                url, data = self._cover_results.get_nowait()
            except Empty:
                break
            self._cover_jobs.discard(url)
            pixmap = QPixmap()
            if not data or len(data) > _MAX_IMAGE_SIZE or not pixmap.loadFromData(data):
                self._image_failed.add(url)
                self._cover_urls.pop(url, None)
                path = self._image_cache_file(url)
                if path is not None:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue
            self._save_cover(url, data)
            pixmap = pixmap.scaled(QSize(900, 600), Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
            if len(self._pixmaps) >= 32:
                self._pixmaps.pop(next(iter(self._pixmaps)))
            self._pixmaps[url] = pixmap
            for cover in self._cover_urls.pop(url, []):
                cover.set_pixmap(pixmap)
        self._pump_covers()

    def shutdown(self) -> None:
        self._closing = True
        self._poll.stop()
        self._layout_timer.stop()
        self._cover_urls.clear()
        self._cover_queue.clear()
        # Сетевые daemon-потоки не держат виджеты и завершатся по timeout клиента.


def _style() -> str:
    """Локальная тема витрины: тёмная графитово-зелёная база и тёплое золото."""
    return f'''
QWidget#dashboardPage {{ background: {BG}; }}
QLabel#dashboardTitle {{ font-family: "Unbounded", "Golos Text", sans-serif;
    font-weight: 700; font-size: 20px; color: {TEXT}; }}
QLabel#dashboardOverline {{ font-size: 10px; font-weight: 600; color: {ACCENT_LIGHT}; letter-spacing: 1px; }}
QLabel#dashboardDim {{ font-size: 12px; color: {DIM}; }}
QLabel#dashboardStatTitle {{ font-size: 13px; font-weight: 600; color: {TEXT}; }}
QLabel#dashboardValue {{ font-size: 27px; font-weight: 700; color: {ACCENT_PALE}; }}
QFrame#dashboardStat {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
    stop:0 {CARD_A}, stop:1 {CARD}); border: 1px solid {BORDER}; border-radius: 9px; }}
QFrame#dashboardFeatured {{ background: transparent; border: 0; }}
QLabel#dashboardHeroKicker {{ color: {ACCENT_PALE}; font-size: 12px; font-weight: 600; letter-spacing: 1px; }}
QLabel#dashboardFeaturedName {{ font-size: 30px; font-weight: 700; color: {TEXT}; }}
QLabel#dashboardHeroMeta {{ color: {DIM}; font-size: 14px; }}
QLabel#dashboardHeroMetrics {{ color: {ACCENT_LIGHT}; font-size: 15px; font-weight: 600; }}
QPushButton#dashboardHeroAction {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
    stop:0 {ACCENT_LIGHT}, stop:1 {ACCENT_DARK}); color: {BG}; border: 1px solid {ACCENT_LIGHT};
    padding: 11px 15px; border-radius: 8px; font-size: 15px; font-weight: 700; }}
QPushButton#dashboardHeroAction:hover, QPushButton#dashboardHeroAction:focus {{ background: {ACCENT_PALE}; }}
QPushButton#dashboardHeroAction:disabled {{ background: {CARD}; color: {DIM}; border-color: {BORDER}; }}
QPushButton#dashboardHeroCatalog {{ background: rgba(15, 20, 17, 0.68); border: 1px solid {ACCENT_DARK};
    border-radius: 8px; color: {ACCENT_PALE}; padding: 11px 10px; font-size: 13px; }}
QPushButton#dashboardHeroCatalog:hover, QPushButton#dashboardHeroCatalog:focus {{ border-color: {ACCENT_PALE}; }}
QPushButton#dashboardQuick {{ color: {DIM}; background: {CARD}; border: 1px solid {BORDER};
    padding: 6px 12px; font-size: 12px; border-radius: 7px; }}
QPushButton#dashboardQuick:hover, QPushButton#dashboardQuick:focus {{ color: {ACCENT_PALE}; border-color: {ACCENT_DARK}; }}
QLabel#dashboardSection {{ font-size: 21px; font-weight: 700; color: {TEXT}; }}
QLabel#dashboardStatus {{ color: {DIM}; font-size: 11px; }}
QPushButton#dashboardRailArrow {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 7px;
    color: {ACCENT_PALE}; font-size: 22px; font-weight: 700; padding: 0px; }}
QPushButton#dashboardRailArrow:hover, QPushButton#dashboardRailArrow:focus {{ border-color: {ACCENT}; }}
QPushButton#dashboardRailArrow:disabled {{ color: {BORDER}; background: {SIDEBAR}; }}
QPushButton#dashboardRailLink {{ color: {ACCENT_LIGHT}; border: 1px solid transparent;
    padding: 6px 8px; background: transparent; font-size: 12px; }}
QPushButton#dashboardRailLink:hover, QPushButton#dashboardRailLink:focus {{ color: {ACCENT_PALE}; border-color: {ACCENT_DARK}; }}
QScrollArea#dashboardRail {{ background: transparent; border: 0; }}
QScrollArea#dashboardRail QScrollBar:horizontal {{ height: 7px; background: {SIDEBAR}; border-radius: 3px; margin: 0; }}
QScrollArea#dashboardRail QScrollBar::handle:horizontal {{ background: {BORDER}; border-radius: 3px; min-width: 22px; }}
QScrollArea#dashboardRail QScrollBar::handle:horizontal:hover {{ background: {ACCENT_DARK}; }}
QScrollArea#dashboardRail QScrollBar::add-line:horizontal, QScrollArea#dashboardRail QScrollBar::sub-line:horizontal {{ width: 0; }}
QFrame#dashboardCard {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
    stop:0 {CARD_A}, stop:1 {SIDEBAR}); border-radius: 10px; border: 1px solid {BORDER}; }}
QFrame#dashboardCard:hover {{ border-color: {ACCENT_DARK}; }}
QLabel#dashboardCardName {{ font-size: 14px; font-weight: 600; color: {TEXT}; }}
QLabel#dashboardMetric {{ font-size: 12px; color: {ACCENT_LIGHT}; }}
QPushButton#dashboardCardAction {{ background: {CARD}; color: {ACCENT_LIGHT}; border: 1px solid {ACCENT_DARK};
    border-radius: 6px; padding: 5px 8px; font-size: 11px; font-weight: 600; }}
QPushButton#dashboardCardAction:hover, QPushButton#dashboardCardAction:focus {{ color: {ACCENT_PALE}; border-color: {ACCENT_PALE}; }}
QPushButton#dashboardCardAction:disabled {{ color: {DIM}; border-color: {BORDER}; }}
'''
