"""Read-only GameBanana details, fetched when opened instead of for every card."""
from __future__ import annotations

from html.parser import HTMLParser
from collections import OrderedDict
from datetime import datetime
import re

from PyQt6.QtCore import Qt, QUrl, QSize, QEvent, QTimer, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QPixmap, QIcon
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply
from PyQt6.QtWidgets import (QApplication, QWidget, QFrame, QBoxLayout, QScrollArea, QListWidget, QListWidgetItem, QLabel, QPushButton, QHBoxLayout, QVBoxLayout, QGridLayout, QSizePolicy)

from dlmm.api.gamebanana import ModRecord, canonical_profile_url, is_preview_image_url
from dlmm.ui.widgets import open_mod_source, human_size
from dlmm import __version__
from dlmm.ui.theme import BG, CARD, CARD_A, CARD_HOVER, BORDER, TEXT, DIM, ACCENT, ACCENT_PALE, ACCENT_DARK


def _count_ru(value):
    n = max(0, int(value))
    for unit, name in ((1_000_000_000, "млрд"), (1_000_000, "млн"), (1_000, "тыс.")):
        if n >= unit:
            number = f"{n/unit:.1f}".rstrip("0").rstrip(".").replace(".", ",")
            return f"{number} {name}"
    return str(n)


class _DescriptionParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        elif not self.hidden:
            if tag == "li":
                self.parts.append("\n• ")
            elif tag in {"br", "p", "div", "h1", "h2", "h3", "h4", "tr"}:
                self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        elif not self.hidden and tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_description(value: str) -> str:
    parser = _DescriptionParser()
    parser.feed(str(value or ""))
    parser.close()
    return re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", "".join(parser.parts)).strip()


class _FileList(QListWidget):
    """Show file alternatives directly, while keeping a simple selection API."""
    def addItem(self, text, file_id=None):
        item = QListWidgetItem(text)
        item.setData(Qt.ItemDataRole.UserRole, file_id)
        item.setToolTip(text)
        item.setSizeHint(QSize(0, 52))
        super().addItem(item)

    def setCurrentIndex(self, index):
        self.setCurrentRow(index)

    def currentIndex(self):
        return self.currentRow()

    def currentData(self):
        item = self.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None


def _text(value="", name="", wrap=False):
    label = QLabel(value)
    label.setObjectName(name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return label


def _panel(name="marketPanel"):
    widget = QFrame()
    widget.setObjectName(name)
    return widget


class ModDetailsPage(QWidget):
    retry_requested = pyqtSignal()
    back_requested = pyqtSignal()
    install_requested = pyqtSignal(object, object)
    favorite_requested = pyqtSignal(object, bool)
    update_translation_requested = pyqtSignal(object)

    def __init__(self, record: ModRecord, parent=None):
        super().__init__(parent)
        self.record = record
        self.setObjectName("modDetailsPage")
        self.setStyleSheet(f"""
            QWidget#modDetailsPage, QWidget#modDetailsBody {{ background: {BG}; }}
            QFrame#marketPanel {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}
            QFrame#marketHero {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 {CARD_A},stop:1 {BG}); border: 1px solid {ACCENT_DARK}; border-radius: 12px; }}
            QLabel#marketKicker {{ font-size: 11px; font-weight: 700; color: {ACCENT}; letter-spacing: 1px; }}
            QLabel#marketTitle {{ font-size: 28px; font-weight: 800; color: {TEXT}; }}
            QLabel#marketSection {{ font-size: 17px; font-weight: 700; color: {TEXT}; }}
            QLabel#marketSub {{ font-size: 12px; color: {DIM}; }}
            QLabel#marketMetric {{ font-size: 23px; font-weight: 800; color: {ACCENT_PALE}; }}
            QLabel#marketDescription {{ font-size: 15px; color: {TEXT}; }}
            QLabel#marketBadge {{ color: {ACCENT_PALE}; background: {CARD_HOVER}; border-radius: 7px; padding: 5px 8px; font-size: 12px; font-weight: 600; }}
            QListWidget#marketFiles {{ color: {TEXT}; background: {BG}; border: 1px solid {BORDER}; border-radius: 8px; outline: none; }}
            QListWidget#marketFiles::item {{ padding: 7px 10px; border-bottom: 1px solid {BORDER}; }}
            QListWidget#marketFiles::item:selected {{ background: {CARD_HOVER}; color: {ACCENT_PALE}; border-left: 3px solid {ACCENT}; }}
            QListWidget#marketFiles::item:hover {{ background: {CARD_A}; }}
            QPushButton#marketThumbnail {{ padding: 2px; background: {BG}; border: 1px solid {BORDER}; border-radius: 6px; }}
            QPushButton#marketThumbnail:checked {{ border: 2px solid {ACCENT}; }}
        """)
        self._nam = QNetworkAccessManager(self)
        self._nam.finished.connect(self._image_finished)
        self._urls: list[str] = []
        self._images: OrderedDict[str, QPixmap] = OrderedDict()
        self._failed: set[str] = set()
        self._requested: set[str] = set()
        self._index = 0
        self._profile_loading = True
        self._thumb_buttons = []
        self._thumb_sources = {}
        self._thumb_pending = set()
        self._thumbs = {}
        self._files = []
        self._installed = False
        self._queued = False
        self._origin_label = ""
        self._favorite = False
        self._hero_url = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        toolbar = QHBoxLayout()
        back = QPushButton("← Назад")
        back.clicked.connect(self.back_requested)
        toolbar.addWidget(back)
        self.breadcrumb = QLabel("СТРАНИЦА МОДА")
        self.breadcrumb.setObjectName("dim")
        self.breadcrumb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(self.breadcrumb, 1)
        self.favorite_btn = QPushButton("☆")
        self.favorite_btn.setCheckable(True)
        self.favorite_btn.setFixedSize(38, 32)
        self.favorite_btn.clicked.connect(self._favorite_clicked)
        self.favorite_btn.setToolTip("Добавить в избранное")
        self.favorite_btn.setAccessibleName("Добавить в избранное")
        toolbar.addWidget(self.favorite_btn)
        self.share_btn = QPushButton("Поделиться")
        self.share_btn.setEnabled(bool(canonical_profile_url(record)))
        self.share_btn.clicked.connect(self._share)
        toolbar.addWidget(self.share_btn)
        self.source = QPushButton("GameBanana ↗")
        self.source.setAccessibleName("Открыть страницу мода на GameBanana")
        self.source.setEnabled(bool(canonical_profile_url(record)))
        self.source.clicked.connect(lambda: open_mod_source(record, self))
        toolbar.addWidget(self.source)
        root.addLayout(toolbar)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        host.setObjectName("modDetailsBody")
        host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(host)
        layout.setContentsMargins(18, 12, 18, 22)
        layout.setSpacing(12)
        self.scroll.setWidget(host)
        root.addWidget(self.scroll, 1)

        hero = _panel("marketHero")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(18, 15, 18, 16)
        hero_layout.setSpacing(7)
        kicker = _text("DEADLOCKRU   /   КАТАЛОГ СООБЩЕСТВА", "marketKicker")
        hero_layout.addWidget(kicker)
        self.title = _text(record.name, "marketTitle", True)
        hero_layout.addWidget(self.title)
        self.metadata = _text("", "marketSub", True)
        hero_layout.addWidget(self.metadata)
        badges = QHBoxLayout()
        self.category = _text("", "marketBadge", True)
        badges.addWidget(self.category)
        self.version = _text("", "marketBadge")
        badges.addWidget(self.version)
        self.warning = _text("", "warn", True)
        badges.addWidget(self.warning, 1)
        hero_layout.addLayout(badges)
        self.metrics = QGridLayout()
        self.metrics.setSpacing(8)
        self.metric_values = {}
        for i, (name, label) in enumerate((("downloads", "СКАЧИВАНИЯ"),
                                          ("likes", "ЛАЙКИ"), ("views", "ПРОСМОТРЫ"))):
            box = _panel()
            column = QVBoxLayout(box)
            column.setContentsMargins(12, 8, 12, 8)
            column.setSpacing(2)
            val = _text("—", "marketMetric")
            self.metric_values[name] = val
            column.addWidget(val)
            column.addWidget(_text(label, "marketKicker"))
            self.metrics.addWidget(box, 0, i)
        hero_layout.addLayout(self.metrics)
        layout.addWidget(hero)
        self.product_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.product_row.setSpacing(12)
        gallery_panel = _panel()
        gallery_layout = QVBoxLayout(gallery_panel)
        gallery_layout.setContentsMargins(12, 12, 12, 12)
        gallery_layout.setSpacing(8)
        gallery_title = QHBoxLayout()
        gallery_title.addWidget(_text("Галерея", "marketSection"), 1)
        self.count = _text("Скриншоты", "marketSub")
        self.count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        gallery_title.addWidget(self.count)
        gallery_layout.addLayout(gallery_title)
        self.product_row.addWidget(gallery_panel, 7, Qt.AlignmentFlag.AlignTop)
        self.image = _text("Загружаем скриншоты…", "preview", True)
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumHeight(190)
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.image.installEventFilter(self)
        gallery_layout.addWidget(self.image)
        controls = QHBoxLayout()
        self.prev = QPushButton("←")
        self.prev.setAccessibleName("Предыдущий скриншот")
        self.prev.clicked.connect(lambda: self._move(-1))
        self.next = QPushButton("→")
        self.next.setAccessibleName("Следующий скриншот")
        self.next.clicked.connect(lambda: self._move(1))
        self.image_retry = QPushButton("Повторить загрузку")
        self.image_retry.clicked.connect(self._retry_image)
        self.original = QPushButton("Оригинал ↗")
        self.original.clicked.connect(self._open_original)
        controls.addWidget(self.prev)
        controls.addWidget(self.next)
        controls.addStretch()
        controls.addWidget(self.image_retry)
        controls.addWidget(self.original)
        gallery_layout.addLayout(controls)
        self.thumbnails = QScrollArea()
        self.thumbnails.setWidgetResizable(True)
        self.thumbnails.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.thumbnails.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.thumbnails.setFixedHeight(72)
        thumbnail_host = QWidget()
        self.thumbnail_layout = QHBoxLayout(thumbnail_host)
        self.thumbnail_layout.setContentsMargins(0, 0, 0, 0)
        self.thumbnail_layout.setSpacing(6)
        self.thumbnail_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.thumbnails.setWidget(thumbnail_host)
        gallery_layout.addWidget(self.thumbnails)
        self.thumbnails.hide()

        side = QWidget()
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.setSpacing(10)
        self.product_row.addWidget(side, 4, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(self.product_row)

        files_panel = _panel()
        files_layout = QVBoxLayout(files_panel)
        files_layout.setContentsMargins(14, 14, 14, 14)
        files_layout.setSpacing(9)
        files_layout.addWidget(_text("Файлы и установка", "marketSection"))
        self.file_count = _text("Загружаем файлы…", "marketSub", True)
        files_layout.addWidget(self.file_count)
        self.file_choice = _FileList()
        self.file_choice.setObjectName("marketFiles")
        self.file_choice.setWordWrap(True)
        self.file_choice.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.file_choice.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.file_choice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.file_choice.setFixedHeight(58)
        self.file_choice.currentRowChanged.connect(self._file_changed)
        files_layout.addWidget(self.file_choice)
        self.file_info = _text("", "marketSub", True)
        files_layout.addWidget(self.file_info)
        self.install_btn = QPushButton("Установить")
        self.install_btn.setObjectName("primary")
        self.install_btn.setMinimumHeight(42)
        self.install_btn.clicked.connect(self._install_current)
        files_layout.addWidget(self.install_btn)
        side_layout.addWidget(files_panel)

        author_panel = _panel()
        author_layout = QVBoxLayout(author_panel)
        author_layout.setContentsMargins(14, 12, 14, 14)
        author_layout.setSpacing(7)
        author_layout.addWidget(_text("Характеристики", "marketSection"))
        hero_row = QHBoxLayout()
        self.hero_icon = _text("", "preview")
        self.hero_icon.setFixedSize(66, 66)
        self.hero_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hero_icon.hide()
        hero_row.addWidget(self.hero_icon)
        self.hero_value = _text("", "marketBadge", True)
        self.hero_value.hide()
        hero_row.addWidget(self.hero_value, 1)
        author_layout.addLayout(hero_row)
        self.characteristics = QGridLayout()
        self.characteristics.setSpacing(8)
        self.char_values = {}
        for i, (key, label) in enumerate((
                ("type", "Тип"), ("sound", "Звук"), ("version", "Версия"),
                ("author", "Автор"), ("added", "Добавлен"), ("modified", "Обновлён"),
                ("credits", "Участники"))):
            key_label = _text(label, "marketSub")
            value = _text("—", "", True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.characteristics.addWidget(key_label, i, 0, Qt.AlignmentFlag.AlignTop)
            self.characteristics.addWidget(value, i, 1)
            self.char_values[key] = (key_label, value)
        self.characteristics.setColumnStretch(1, 1)
        author_layout.addLayout(self.characteristics)
        self.tags_info = _text("", "marketSub", True)
        author_layout.addWidget(self.tags_info)
        self.tags_info.hide()
        side_layout.addWidget(author_panel)
        side_layout.addStretch()

        updates_panel = _panel()
        self.updates_layout = QVBoxLayout(updates_panel)
        self.updates_layout.setContentsMargins(18, 16, 18, 18)
        self.updates_layout.setSpacing(10)
        updates_header = QHBoxLayout()
        updates_header.addWidget(_text("История обновлений", "marketSection"), 1)
        self.updates_count = _text("", "marketBadge")
        updates_header.addWidget(self.updates_count)
        self.retry = QPushButton("Повторить запрос")
        self.retry.clicked.connect(self.retry_requested)
        self.retry.hide()
        updates_header.addWidget(self.retry)
        self.updates_layout.addLayout(updates_header)
        self.status = _text("Загружаем данные мода…", "marketSub", True)
        self.updates_layout.addWidget(self.status)
        self.update_cards = QWidget()
        self.update_card_layout = QVBoxLayout(self.update_cards)
        self.update_card_layout.setContentsMargins(0, 0, 0, 0)
        self.update_card_layout.setSpacing(8)
        self.updates_layout.addWidget(self.update_cards)
        layout.addWidget(updates_panel)
        license_panel = _panel()
        license_layout = QVBoxLayout(license_panel)
        license_layout.setContentsMargins(18, 14, 18, 14)
        license_layout.setSpacing(8)
        license_layout.addWidget(_text("Лицензия", "marketSection"))
        self.license_text = _text("Лицензия не указана автором", "marketSub", True)
        self.license_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        license_layout.addWidget(self.license_text)
        layout.addWidget(license_panel)
        layout.addStretch(1)
        self._update_metadata({})
        self._render_image()
        self._update_install()

    def set_origin_label(self, origin):
        self._origin_label = origin
        self._restore_breadcrumb()

    def _restore_breadcrumb(self):
        origin = self._origin_label
        self.breadcrumb.setText(f"{origin}  /  СТРАНИЦА МОДА" if origin else "СТРАНИЦА МОДА")

    def _share(self):
        url = canonical_profile_url(self.record)
        if url:
            QApplication.clipboard().setText(url)
            self.breadcrumb.setText("Ссылка скопирована")
            self.share_btn.setText("Скопировано")
            QTimer.singleShot(2200, self._restore_share)

    def _restore_share(self):
        self.share_btn.setText("Поделиться")
        self._restore_breadcrumb()

    def _favorite_clicked(self, checked):
        self.set_favorite(checked)
        self.favorite_requested.emit(self.record, checked)

    def set_favorite(self, favorite):
        self._favorite = bool(favorite)
        self.favorite_btn.blockSignals(True)
        self.favorite_btn.setChecked(self._favorite)
        self.favorite_btn.setText("★" if self._favorite else "☆")
        action = "Убрать из избранного" if self._favorite else "Добавить в избранное"
        self.favorite_btn.setAccessibleName(action)
        self.favorite_btn.setToolTip(action)
        self.favorite_btn.blockSignals(False)

    @staticmethod
    def _type_label(category, model):
        if str(model).casefold() == "sound":
            return "Звуковой мод"
        key = str(category).casefold()
        for title, spellings in (
            ("Скин героя", ("skins", "skin")),
            ("Интерфейс", ("hud", "interface", "ui")),
            ("Замена модели", ("model replacement", "models")),
            ("Улучшения и исправления", ("quality of life", "fixes")),
            ("Карты", ("maps", "map")),
            ("Игровой процесс", ("gameplay",)),
            ("Анимации", ("animations", "animation")),
            ("Звуковой мод", ("sound", "audio")),
            ("Прочее", ("other", "misc"))):
            if any(key.startswith(v) for v in spellings):
                return title
        return "Модификация"

    @staticmethod
    def _date_label(date):
        if isinstance(date, (int, float)) and date > 0:
            try:
                return datetime.fromtimestamp(date).strftime("%d.%m.%Y")
            except (ValueError, OSError, OverflowError):
                pass
        if isinstance(date, str):
            return date
        return "Не указано"

    @staticmethod
    def _sound_label(status):
        if status is True or str(status).casefold() in {"present", "confirmed", "yes", "has_sound", "sound", "есть", "подтверждён", "подтвержден", "да"}:
            return "Есть"
        if status is False or str(status).casefold() in {"absent", "none", "no", "no_sound", "нет"}:
            return "Нет"
        if isinstance(status, str) and re.search(r"[А-Яа-яЁё]", status):
            return status
        return "Не подтверждён"

    @staticmethod
    def _russian_text(text, fallback="Подробности на GameBanana"):
        source = plain_description(text)
        if not source:
            return ""
        return source if re.search(r"[А-Яа-яЁё]", source) else fallback

    @staticmethod
    def _license_label(license_text):
        """Keep recognized identifiers exact; do not pretend to translate licence terms."""
        source = plain_description(license_text)
        if not source:
            return "Лицензия не указана автором"
        if re.search(r"[А-Яа-яЁё]", source):
            return source
        low = source.casefold()
        if "creative commons" in low:
            kind = "CC"
            if "attribution" in low:
                kind += " BY"
            if "noncommercial" in low or "non-commercial" in low:
                kind += "-NC"
            if "sharealike" in low or "share alike" in low:
                kind += "-SA"
            if "noderivs" in low or "no derivatives" in low:
                kind += "-ND"
            version = re.search(r"\b[1-4]\.[05]\b", source)
            return kind + (" " + version.group(0) if version else "") + " · Условия на GameBanana"
        for label in ("MIT", "GPL-3.0", "GPL-2.0", "Apache-2.0", "BSD-3-Clause", "BSD-2-Clause", "CC0"):
            if re.search(r"(?<![A-Za-z0-9])" + re.escape(label) + r"(?![A-Za-z0-9])", source, re.I):
                return label + " · Условия на GameBanana"
        return "Условия лицензии на GameBanana"

    def _update_metadata(self, profile):
        r = self.record
        author = profile.get("author") or r.author or "Автор неизвестен"
        version = profile.get("version") or r.version
        added = profile.get("date_added") or r.date_added
        modified = profile.get("date_modified") or r.date_modified
        category = profile.get("category") or r.category
        label = self._type_label(category, r.model)
        self.metadata.setText(f"Автор: {author}   ·   Профиль GameBanana №{r.mod_id}")
        self.category.setText(label)
        self.version.setText(f"Версия {version}" if version else "Версия не указана")
        self.warning.setText("Устарел по данным GameBanana" if profile.get("obsolete") is True or r.obsolete is True else "")
        for key in ("downloads", "likes", "views"):
            val = profile.get(key)
            if val is None and key != "downloads":
                val = getattr(r, key, None)
            self.metric_values[key].setText(_count_ru(val) if isinstance(val, int) else "—")
        status = profile.get("sound_status")
        if status is None and r.model.casefold() == "sound":
            status = True
        values = {"type": label, "sound": self._sound_label(status), "version": version or "Не указана",
                  "author": author, "added": self._date_label(added), "modified": self._date_label(modified),
                  "credits": ", ".join(dict.fromkeys(profile.get("credits") or ()))}
        for key, value in values.items():
            caption, widget = self.char_values[key]
            widget.setText(str(value))
            caption.setVisible(bool(value))
            widget.setVisible(bool(value))
        hero = str(profile.get("hero_name") or "")
        self.hero_value.setText(f"Герой: {hero}" if hero else "")
        self.hero_value.setVisible(bool(hero))
        self._load_hero_icon(str(profile.get("hero_icon") or "") if hero else "")
        tags = profile.get("tags") or ()
        ru_tags = [str(tag) for tag in tags if re.search(r"[А-Яа-яЁё]", str(tag))]
        self.tags_info.setText("Метки: " + ", ".join(ru_tags) if ru_tags else "Метки на GameBanana")
        self.tags_info.setToolTip(", ".join(tags))
        self.tags_info.setVisible(bool(tags))
        license_source = plain_description(profile.get("license", ""))
        self.license_text.setText(str(profile.get("license_display") or self._license_label(license_source)))
        self.license_text.setToolTip(license_source)

    def _load_hero_icon(self, url):
        self.hero_icon.hide()
        if not url:
            return
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(url)
        except ValueError:
            return
        if not parts.path.lower().endswith((".png", ".webp", ".jpg", ".jpeg")):
            return
        if parts.scheme != "https" or parts.netloc.lower() not in {
                "assets-bucket.deadlock-api.com", "assets.deadlock-api.com", "cdn.deadlock-api.com", "api.deadlock-api.com",
                "deadlockru.ru", "www.deadlockru.ru", "images.gamebanana.com"}:
            return
        if parts.netloc.lower() in {"deadlockru.ru", "www.deadlockru.ru"} and not (parts.path.startswith("/img/heroes/") and parts.path.lower().endswith(".webp")):
            return
        self._hero_url = url
        req = QNetworkRequest(QUrl(url))
        req.setTransferTimeout(15000)
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy)
        reply = self._nam.get(req)
        reply.setProperty("heroIcon", url)

    @staticmethod
    def _change_label(kind):
        if isinstance(kind, str) and re.search(r"[А-Яа-яЁё]", kind):
            return kind
        key = str(kind or "").casefold().replace(" ", "").replace("-", "")
        return {"addition":"Добавлено", "added":"Добавлено", "new":"Добавлено",
                "bugfix":"Исправлено", "fix":"Исправлено", "fixed":"Исправлено",
                "adjustment":"Изменено", "change":"Изменено", "changed":"Изменено",
                "improvement":"Улучшено", "improved":"Улучшено", "optimization":"Оптимизировано",
                "removal":"Удалено", "removed":"Удалено", "refactor":"Переработано",
                "tweak":"Настроено", "feature":"Добавлено", "overhaul":"Переработано"}.get(key, "Изменение")

    def _show_updates(self, profile):
        while self.update_card_layout.count():
            item = self.update_card_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        updates = [u for u in profile.get("updates") or () if isinstance(u, dict)]
        count = profile.get("updates_count")
        self.updates_count.setText(str(count if isinstance(count, int) else len(updates)))
        self.updates_count.setVisible(bool(updates or isinstance(count, int)))
        if profile.get("updates_error"):
            self.status.setText("Не удалось получить историю обновлений. Данные могут быть неполными.")
            self.retry.show()
        elif not updates:
            self.status.setText("Автор не опубликовал журнал изменений на GameBanana." if count == 0 else
                                "История изменений пока недоступна.")
        else:
            total = count if isinstance(count, int) else len(updates)
            self.status.setText(f"Последние {min(3, len(updates))} из {total} обновлений · GameBanana" if total > 3 else
                                "Опубликованные автором изменения · GameBanana")
        for item in updates[:3]:
            panel = _panel()
            column = QVBoxLayout(panel)
            column.setContentsMargins(13, 10, 13, 10)
            column.setSpacing(6)
            heading = QHBoxLayout()
            original_title = plain_description(item.get("title", ""))
            title = self._russian_text(original_title, "Обновление") or "Обновление"
            version = plain_description(item.get("version", ""))
            if version and version not in title:
                title = f"{title}  ·  Версия {version}"
            title_widget = _text(title, "marketSection", True)
            title_widget.setToolTip(plain_description(item.get("title_original") or original_title))
            heading.addWidget(title_widget, 1)
            date = self._date_label(item.get("date"))
            heading.addWidget(_text(date, "marketSub"))
            column.addLayout(heading)
            for change in item.get("changes") or ():
                if not isinstance(change, dict):
                    continue
                text = plain_description(change.get("text", ""))
                if not text:
                    continue
                row = QHBoxLayout()
                kind = str(change.get("kind") or "")
                row.addWidget(_text(self._change_label(kind), "marketBadge"), 0, Qt.AlignmentFlag.AlignTop)
                body = _text(self._russian_text(text), "", True)
                body.setToolTip(plain_description(change.get("original") or text))
                body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                row.addWidget(body, 1)
                column.addLayout(row)
            self.update_card_layout.addWidget(panel)

    def loading(self):
        self._profile_loading = True
        self.status.setText("Загружаем данные мода…")
        self.retry.hide()
        self._render_image()
        self._update_install()

    def set_profile(self, profile):
        self._profile_loading = False
        self.status.setToolTip("")
        self.title.setText(profile.get("name") or self.record.name)
        self._update_metadata(profile)
        self.retry.hide()
        self._show_updates(profile)
        self._files = profile.get("files") or []
        self.file_count.setText(f"Выберите файл · доступно: {len(self._files)}" if self._files else "Нет доступных файлов")
        self.file_choice.blockSignals(True)
        self.file_choice.clear()
        for f in self._files:
            self.file_choice.addItem(f"{f.name}\n{human_size(f.size)}  ·  {_count_ru(f.downloads)} скачиваний", f.file_id)
        if self._files:
            self.file_choice.setCurrentRow(0)
        self.file_choice.setFixedHeight(max(58, min(len(self._files), 4) * 52 + 6))
        self.file_choice.blockSignals(False)
        self._file_changed()
        self._update_install()
        urls = profile.get("preview_urls") or [profile.get("preview_url") or self.record.preview_url]
        self._set_gallery(urls, profile.get("preview_thumbnails"))
        if any(isinstance(update, dict) and (update.get("needs_ru") or
               any(isinstance(change, dict) and change.get("needs_ru")
                   for change in update.get("changes") or ()))
               for update in profile.get("updates") or ()):
            self.update_translation_requested.emit(profile)

    def set_translated_updates(self, profile):
        # Asynchronous enrichment touches only update history, not gallery or files.
        self._show_updates(profile)

    def set_error(self, message):
        self._profile_loading = False
        self.status.setText("Не удалось загрузить сведения о моде. Повторите запрос или откройте GameBanana.")
        self.status.setToolTip(str(message))
        self.retry.show()
        if not self._files:
            self.file_count.setText("Файлы недоступны")
        self._update_install()
        self._set_gallery([self.record.preview_url])

    def _file_changed(self):
        i = self.file_choice.currentIndex()
        if 0 <= i < len(self._files):
            f = self._files[i]
            info = f"{_count_ru(f.downloads)} скачиваний"
            if f.date_added:
                info += "  ·  Добавлен " + datetime.fromtimestamp(f.date_added).strftime("%d.%m.%Y")
            if f.description:
                variant = plain_description(f.description)
                known = {"original mod colors": "Оригинальная цветовая схема", "neonprime colors": "Цветовая схема NeonPrime", "white color scheme": "Белая цветовая схема", "red color scheme": "Красная цветовая схема", "louder version": "Более громкий вариант"}
                info += "\n" + known.get(variant.casefold().rstrip("."), self._russian_text(variant, "Описание варианта на GameBanana"))
            self.file_info.setToolTip(plain_description(f.description))
            info += "\n" + f.check_label()
            self.file_info.setText(info)
        else:
            self.file_info.setText("Список файлов пока недоступен" if self._profile_loading else "Нет доступных файлов")

    def set_install_state(self, installed, queued):
        self._installed, self._queued = installed, queued
        self._update_install()

    def _update_install(self):
        self.install_btn.setText("В очереди / загрузка…" if self._queued else "Установлен" if self._installed else "Установить")
        self.file_choice.setEnabled(bool(self._files) and not self._queued)
        self.install_btn.setEnabled(bool(self._files) and not self._queued and not self._installed)

    def _install_current(self):
        file_id = self.file_choice.currentData()
        if file_id is not None and not self._queued and not self._installed:
            self.install_requested.emit(self.record, file_id)

    def _set_gallery(self, urls, thumbnails=None):
        self._urls = list(dict.fromkeys(url for url in urls if is_preview_image_url(url)))
        self._thumb_sources = thumbnails or {}
        self._index = 0
        while self.thumbnail_layout.count():
            item = self.thumbnail_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._thumb_buttons = []
        for i, url in enumerate(self._urls):
            btn = QPushButton(str(i + 1))
            btn.setObjectName("marketThumbnail")
            btn.setCheckable(True)
            btn.setFixedSize(88, 55)
            btn.setIconSize(QSize(82, 49))
            btn.setToolTip(f"Скриншот {i + 1}")
            btn.clicked.connect(lambda _checked, n=i: self._select_image(n))
            self.thumbnail_layout.addWidget(btn)
            self._thumb_buttons.append(btn)
        self.thumbnails.setVisible(len(self._urls) > 1)
        self._render_image()
        self._load_current()
        self._load_thumb_window()

    def _select_image(self, index):
        self._index = max(0, min(len(self._urls) - 1, index))
        self._render_image()
        self._load_current()
        self._load_thumb_window()
        if self._thumb_buttons:
            self.thumbnails.ensureWidgetVisible(self._thumb_buttons[self._index])

    def _move(self, offset):
        self._select_image(self._index + offset)

    def _load_thumb_window(self):
        # Load the small CDN thumbnails near the current slide, never use a
        # thumbnail as the main image. Missing small files remain numbered.
        for url in self._urls[max(0, self._index - 3):self._index + 7]:
            src = self._thumb_sources.get(url)
            if not src or not is_preview_image_url(src) or url in self._thumb_pending or url in self._thumbs:
                continue
            self._thumb_pending.add(url)
            request = QNetworkRequest(QUrl(src))
            request.setTransferTimeout(15000)
            request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                                 QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy)
            reply = self._nam.get(request)
            reply.setProperty("thumbnailFor", url)

    def _render_thumbnails(self):
        for i, (url, button) in enumerate(zip(self._urls, self._thumb_buttons)):
            button.setChecked(i == self._index)
            pix = self._thumbs.get(url)
            if pix is None and url in self._images:
                pix = self._images[url].scaled(82, 49, Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)
                self._thumbs[url] = pix
            if pix is not None and not pix.isNull():
                button.setText("")
                button.setIcon(QIcon(pix))
            else:
                button.setText(str(i + 1))

    def _retry_image(self):
        if not self._urls:
            return
        url = self._urls[self._index]
        self._failed.discard(url)
        self._requested.discard(url)
        self._render_image()
        self._load_current()

    def _open_original(self):
        if self._urls:
            QDesktopServices.openUrl(QUrl(self._urls[self._index]))

    def _load_current(self):
        if not self._urls:
            return
        url = self._urls[self._index]
        if url in self._requested or url in self._images:
            return
        self._requested.add(url)
        req = QNetworkRequest(QUrl(url))
        req.setTransferTimeout(30000)
        req.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, f"DeadlockModManager/{__version__}")
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy)
        reply = self._nam.get(req)
        reply.setProperty("previewUrl", url)

    def _image_finished(self, reply):
        hero = reply.property("heroIcon")
        if isinstance(hero, str) and hero and hero == self._hero_url and not reply.property("previewUrl"):
            pix = QPixmap()
            if reply.error() == QNetworkReply.NetworkError.NoError:
                pix.loadFromData(reply.readAll())
            if not pix.isNull():
                self.hero_icon.setPixmap(pix.scaled(62, 62, Qt.AspectRatioMode.KeepAspectRatio,
                                                    Qt.TransformationMode.SmoothTransformation))
                self.hero_icon.show()
            reply.deleteLater()
            return
        thumb_url = reply.property("thumbnailFor")
        url = reply.property("previewUrl")
        if isinstance(thumb_url, str) and thumb_url and not url:
            self._thumb_pending.discard(thumb_url)
            pix = QPixmap()
            if reply.error() == QNetworkReply.NetworkError.NoError and is_preview_image_url(reply.url().toString()):
                pix.loadFromData(reply.readAll())
            if not pix.isNull():
                self._thumbs[thumb_url] = pix.scaled(82, 49, Qt.AspectRatioMode.KeepAspectRatio,
                                                    Qt.TransformationMode.SmoothTransformation)
            reply.deleteLater()
            self._render_thumbnails()
            return
        self._requested.discard(url)
        pix = QPixmap()
        if (reply.error() == QNetworkReply.NetworkError.NoError
                and is_preview_image_url(reply.url().toString())):
            pix.loadFromData(reply.readAll())
        if pix.isNull():
            self._failed.add(url)
        else:
            self._images[url] = pix
            self._images.move_to_end(url)
            self._failed.discard(url)
            while len(self._images) > 3:
                current = self._urls[self._index] if self._urls else None
                oldest = next(key for key in self._images if key != current)
                del self._images[oldest]
        reply.deleteLater()
        self._render_image()

    def _render_image(self):
        self._render_thumbnails()
        self.prev.setEnabled(self._index > 0)
        self.next.setEnabled(self._index + 1 < len(self._urls))
        self.original.setEnabled(bool(self._urls))
        self.image_retry.hide()
        self.count.setText(f"Скриншот {self._index + 1} из {len(self._urls)}" if self._urls else "Скриншоты")
        if not self._urls:
            self.image.setText("Загружаем скриншоты…" if self._profile_loading else "Скриншоты недоступны")
            return
        url = self._urls[self._index]
        if url in self._images:
            pix = self._images[url]
            self._images.move_to_end(url)
            self.image.setPixmap(pix.scaled(self.image.size().boundedTo(pix.size()),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            self.count.setText(f"Скриншот {self._index+1} из {len(self._urls)} · {pix.width()} × {pix.height()}")
        else:
            self.image.setText("Не удалось загрузить скриншот" if url in self._failed else "Загружаем скриншот…")
            self.image_retry.setVisible(url in self._failed)

    def eventFilter(self, obj, event):
        if obj is getattr(self, "image", None) and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self._render_image)
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 790
        self.product_row.setDirection(QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        self.image.setFixedHeight(max(190, min(410, int(self.width() * (.50 if compact else .34)))))
        self._render_image()
