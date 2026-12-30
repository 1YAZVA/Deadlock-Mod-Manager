"""Read-only GameBanana details, fetched when opened instead of for every card."""
from __future__ import annotations

from html.parser import HTMLParser
from collections import OrderedDict
from datetime import datetime
import re

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply
from PyQt6.QtWidgets import (QWidget, QFrame, QBoxLayout, QScrollArea, QComboBox, QLabel, QPushButton, QHBoxLayout, QVBoxLayout, QSizePolicy)

from dlmm.api.gamebanana import ModRecord, canonical_profile_url, is_preview_image_url
from dlmm.ui.widgets import open_mod_source, human_count, human_size
from dlmm import __version__
from dlmm.ui.theme import BG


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


class ModDetailsPage(QWidget):
    retry_requested = pyqtSignal()
    back_requested = pyqtSignal()
    install_requested = pyqtSignal(object, object)

    def __init__(self, record: ModRecord, parent=None):
        super().__init__(parent)
        self.record = record
        self.setObjectName("modDetailsPage")
        self.setStyleSheet(f"QWidget#modDetailsPage, QWidget#modDetailsBody {{ background: {BG}; }}")
        self._nam = QNetworkAccessManager(self)
        self._nam.finished.connect(self._image_finished)
        self._urls: list[str] = []
        self._images: OrderedDict[str, QPixmap] = OrderedDict()
        self._failed: set[str] = set()
        self._requested: set[str] = set()
        self._index = 0
        self._profile_loading = True
        self._files = []
        self._installed = False
        self._queued = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        toolbar = QHBoxLayout()
        back = QPushButton("← Назад")
        back.clicked.connect(self.back_requested)
        toolbar.addWidget(back)
        self.breadcrumb = QLabel("СТРАНИЦА МОДА")
        self.breadcrumb.setObjectName("dim")
        toolbar.addWidget(self.breadcrumb, 1)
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

        self.title = QLabel(record.name)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        self.title.setStyleSheet("font-weight: 700; font-size: 25px;")
        layout.addWidget(self.title)
        self.metadata = QLabel()
        self.metadata.setTextFormat(Qt.TextFormat.PlainText)
        self.metadata.setWordWrap(True)
        self.metadata.setObjectName("dim")
        self._update_metadata({})
        layout.addWidget(self.metadata)
        self.product_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.product_row.setSpacing(14)
        gallery_panel = QWidget()
        gallery_layout = QVBoxLayout(gallery_panel)
        gallery_layout.setContentsMargins(0, 0, 0, 0)
        self.product_row.addWidget(gallery_panel, 7)
        self.image = QLabel("Загружаем скриншоты…")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumHeight(245)
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.image.setObjectName("preview")
        gallery_layout.addWidget(self.image)
        gallery = QHBoxLayout()
        self.prev = QPushButton("←")
        self.prev.setAccessibleName("Предыдущий скриншот")
        self.prev.clicked.connect(lambda: self._move(-1))
        self.next = QPushButton("→")
        self.next.setAccessibleName("Следующий скриншот")
        self.next.clicked.connect(lambda: self._move(1))
        self.count = QLabel("Скриншоты")
        self.count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_retry = QPushButton("Повторить загрузку")
        self.image_retry.clicked.connect(self._retry_image)
        self.original = QPushButton("Оригинал ↗")
        self.original.clicked.connect(self._open_original)
        gallery.addWidget(self.prev)
        gallery.addWidget(self.count, 1)
        gallery.addWidget(self.next)
        gallery.addWidget(self.image_retry)
        gallery.addWidget(self.original)
        gallery_layout.addLayout(gallery)
        files_panel = QFrame()
        files_panel.setObjectName("panel")
        files_layout = QVBoxLayout(files_panel)
        files_layout.setContentsMargins(14, 14, 14, 14)
        files_layout.setSpacing(10)
        self.product_row.addWidget(files_panel, 3, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(self.product_row)

        files_heading = QLabel("Файлы и установка")
        files_heading.setStyleSheet("font-size: 17px; font-weight: 700;")
        files_layout.addWidget(files_heading)
        self.file_count = QLabel("Загружаем файлы…")
        self.file_count.setObjectName("dim")
        files_layout.addWidget(self.file_count)
        self.file_choice = QComboBox()
        self.file_choice.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.file_choice.currentIndexChanged.connect(self._file_changed)
        files_layout.addWidget(self.file_choice)
        self.file_info = QLabel()
        self.file_info.setObjectName("dim")
        self.file_info.setWordWrap(True)
        self.file_info.setTextFormat(Qt.TextFormat.PlainText)
        files_layout.addWidget(self.file_info)
        self.install_btn = QPushButton("Установить")
        self.install_btn.setObjectName("primary")
        self.install_btn.clicked.connect(self._install_current)
        files_layout.addWidget(self.install_btn)
        self.status = QLabel("Загружаем описание мода…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-weight: 700; font-size: 17px;")
        layout.addWidget(self.status)
        self.retry = QPushButton("Повторить запрос")
        self.retry.clicked.connect(self.retry_requested)
        self.retry.hide()
        layout.addWidget(self.retry)
        self.description = QLabel()
        self.description.setTextFormat(Qt.TextFormat.PlainText)
        self.description.setWordWrap(True)
        self.description.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.description.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.description.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.description)
        self.extra_info = QLabel()
        self.extra_info.setTextFormat(Qt.TextFormat.PlainText)
        self.extra_info.setWordWrap(True)
        self.extra_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.extra_info.setObjectName("dim")
        self.extra_info.hide()
        layout.addWidget(self.extra_info)
        layout.addStretch(1)
        self._render_image()
        self._update_install()

    def set_origin_label(self, origin):
        self.breadcrumb.setText(f"{origin}  /  СТРАНИЦА МОДА" if origin else "СТРАНИЦА МОДА")

    def _update_metadata(self, profile):
        r = self.record
        author = profile.get("author") or r.author or "Автор неизвестен"
        version = profile.get("version") or r.version
        date = profile.get("date_modified") or r.date_modified or profile.get("date_added") or r.date_added
        parts = [f"Автор: {author}", profile.get("category") or r.category or ("Звук" if r.model.casefold()=="sound" else "Мод")]
        if version:
            parts.append(f"Версия: {version}")
        if date:
            parts.append("Дата: " + datetime.fromtimestamp(date).strftime("%d.%m.%Y"))
        parts.extend([f"{human_count(profile.get('likes') or r.likes)} лайков",
                      f"{human_count(profile.get('views') or r.views)} просмотров"])
        if profile.get("downloads"):
            parts.append(f"{human_count(profile['downloads'])} скачиваний")
        if profile.get("obsolete") is True or r.obsolete is True:
            parts.append("Устарел по данным GameBanana")
        self.metadata.setText("   ·   ".join(parts))

    def loading(self):
        self._profile_loading = True
        self.status.setText("Загружаем описание мода…")
        self.retry.hide()
        self._render_image()
        self._update_install()

    def set_profile(self, profile):
        self._profile_loading = False
        self.status.setToolTip("")
        self.title.setText(profile.get("name") or self.record.name)
        self._update_metadata(profile)
        self.description.setText(plain_description(profile.get("description", ""))
                                 or "Автор не добавил описание.")
        extras = []
        if profile.get("credits"):
            extras.append("Авторы: " + ", ".join(dict.fromkeys(profile["credits"])))
        if profile.get("tags"):
            extras.append("Метки: " + ", ".join(profile["tags"]))
        license_text = plain_description(profile.get("license", ""))
        if license_text:
            extras.append("Лицензия: " + license_text)
        self.extra_info.setText("\n\n".join(extras))
        self.extra_info.setVisible(bool(extras))
        self.status.setText("Описание автора (на языке оригинала)")
        self.retry.hide()
        self._files = profile.get("files") or []
        self.file_count.setText(f"Выберите файл · доступно: {len(self._files)}" if self._files else "Нет доступных файлов")
        self.file_choice.blockSignals(True)
        self.file_choice.clear()
        for f in self._files:
            self.file_choice.addItem(f"{f.name}   ·   {human_size(f.size)}", f.file_id)
        self.file_choice.blockSignals(False)
        self._file_changed()
        self._update_install()
        urls = profile.get("preview_urls") or [profile.get("preview_url") or self.record.preview_url]
        self._set_gallery(urls)

    def set_error(self, message):
        self._profile_loading = False
        self.status.setText("Не удалось загрузить описание. Повторите запрос или откройте GameBanana.")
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
            info = f"{human_count(f.downloads)} скачиваний"
            if f.date_added:
                info += "  ·  Добавлен " + datetime.fromtimestamp(f.date_added).strftime("%d.%m.%Y")
            if f.description:
                info += "\n" + plain_description(f.description)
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

    def _set_gallery(self, urls):
        self._urls = list(dict.fromkeys(url for url in urls if is_preview_image_url(url)))
        self._index = 0
        self._render_image()
        self._load_current()

    def _move(self, offset):
        self._index = max(0, min(len(self._urls) - 1, self._index + offset))
        self._render_image()
        self._load_current()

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
        url = reply.property("previewUrl")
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

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 790
        self.product_row.setDirection(QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        self.image.setFixedHeight(max(245, min(470, int(self.width() * (.48 if compact else .39)))))
        self._render_image()
