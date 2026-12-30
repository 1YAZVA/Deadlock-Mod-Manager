"""Read-only GameBanana details, fetched when opened instead of for every card."""
from __future__ import annotations

from html.parser import HTMLParser
import re

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply
from PyQt6.QtWidgets import (QDialog, QLabel, QPushButton, QHBoxLayout, QVBoxLayout,
                             QPlainTextEdit, QSizePolicy)

from dlmm.api.gamebanana import ModRecord, canonical_profile_url, is_preview_image_url
from dlmm.ui.widgets import open_mod_source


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


class ModDetailsDialog(QDialog):
    retry_requested = pyqtSignal()

    def __init__(self, record: ModRecord, parent=None):
        super().__init__(parent)
        self.record = record
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("О моде · GameBanana")
        self.resize(800, 720)
        self.setMinimumSize(450, 490)
        self._nam = QNetworkAccessManager(self)
        self._nam.finished.connect(self._image_finished)
        self._urls: list[str] = []
        self._images: dict[str, QPixmap] = {}
        self._failed: set[str] = set()
        self._requested: set[str] = set()
        self._index = 0
        self._profile_loading = True

        layout = QVBoxLayout(self)
        title = QLabel(record.name)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setStyleSheet("font-weight: 700; font-size: 19px;")
        layout.addWidget(title)
        self.metadata = QLabel(" · ".join(filter(None, [record.author, record.category, record.version])))
        self.metadata.setTextFormat(Qt.TextFormat.PlainText)
        self.metadata.setWordWrap(True)
        self.metadata.setObjectName("dim")
        layout.addWidget(self.metadata)
        self.image = QLabel("Загружаем скриншоты…")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumHeight(155)
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.image.setObjectName("preview")
        layout.addWidget(self.image, 3)
        gallery = QHBoxLayout()
        self.prev = QPushButton("←")
        self.prev.setAccessibleName("Предыдущий скриншот")
        self.prev.clicked.connect(lambda: self._move(-1))
        self.next = QPushButton("→")
        self.next.setAccessibleName("Следующий скриншот")
        self.next.clicked.connect(lambda: self._move(1))
        self.count = QLabel("Скриншоты")
        self.count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        gallery.addWidget(self.prev)
        gallery.addWidget(self.count, 1)
        gallery.addWidget(self.next)
        layout.addLayout(gallery)

        self.status = QLabel("Загружаем описание мода…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.description = QPlainTextEdit()
        self.description.setReadOnly(True)
        self.description.setPlaceholderText("Описание появится после загрузки.")
        layout.addWidget(self.description, 2)
        actions = QHBoxLayout()
        self.retry = QPushButton("Повторить")
        self.retry.clicked.connect(self.retry_requested)
        self.retry.hide()
        actions.addWidget(self.retry)
        actions.addStretch()
        source = QPushButton("Открыть на GameBanana ↗")
        source.setEnabled(bool(canonical_profile_url(record)))
        source.clicked.connect(lambda: open_mod_source(record, self))
        actions.addWidget(source)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.close)
        actions.addWidget(close)
        layout.addLayout(actions)
        self._render_image()

    def loading(self):
        self._profile_loading = True
        self.status.setText("Загружаем описание мода…")
        self.retry.hide()
        self._render_image()

    def set_profile(self, profile):
        self._profile_loading = False
        self.status.setToolTip("")
        self.description.setPlainText(plain_description(profile.get("description", ""))
                                      or "Автор не добавил описание.")
        self.status.setText("Описание автора (на языке оригинала)")
        self.retry.hide()
        urls = profile.get("preview_urls") or [profile.get("preview_url") or self.record.preview_url]
        self._set_gallery(urls)

    def set_error(self, message):
        self._profile_loading = False
        self.status.setText("Не удалось загрузить описание. Повторите запрос или откройте GameBanana.")
        self.status.setToolTip(str(message))
        self.retry.show()
        self._set_gallery([self.record.preview_url])

    def _set_gallery(self, urls):
        self._urls = list(dict.fromkeys(url for url in urls if is_preview_image_url(url)))[:5]
        self._index = 0
        self._render_image()
        # The current screenshot is loaded first, others on demand.
        self._load_current()

    def _move(self, offset):
        self._index = max(0, min(len(self._urls) - 1, self._index + offset))
        self._render_image()
        self._load_current()

    def _load_current(self):
        if not self._urls:
            return
        url = self._urls[self._index]
        if url in self._requested:
            return
        self._requested.add(url)
        req = QNetworkRequest(QUrl(url))
        req.setTransferTimeout(15000)
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy)
        reply = self._nam.get(req)
        reply.setProperty("previewUrl", url)

    def _image_finished(self, reply):
        url = reply.property("previewUrl")
        pix = QPixmap()
        if (reply.error() == QNetworkReply.NetworkError.NoError
                and is_preview_image_url(reply.url().toString())):
            pix.loadFromData(reply.readAll())
        if pix.isNull():
            self._failed.add(url)
        else:
            self._images[url] = pix
        reply.deleteLater()
        self._render_image()

    def _render_image(self):
        self.prev.setEnabled(self._index > 0)
        self.next.setEnabled(self._index + 1 < len(self._urls))
        self.count.setText(f"Скриншот {self._index + 1} из {len(self._urls)}" if self._urls else "Скриншоты")
        if not self._urls:
            self.image.setText("Загружаем скриншоты…" if self._profile_loading else "Скриншоты недоступны")
            return
        url = self._urls[self._index]
        if url in self._images:
            self.image.setPixmap(self._images[url].scaled(self.image.size(),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            self.image.setText("Не удалось загрузить скриншот" if url in self._failed else "Загружаем скриншот…")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render_image()
