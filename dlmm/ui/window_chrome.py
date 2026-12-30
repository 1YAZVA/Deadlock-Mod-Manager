"""Borderless launcher chrome, without duplicating the navigation branding.

Use the platform window manager for movement/resizing where Qt supports it;
mouse-driven fallback keeps the same actions available on other backends.
"""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QPushButton, QWidget

from dlmm.ui.theme import ACCENT_PALE, BORDER, CARD_HOVER, DANGER, DIM, TEXT


_LEFT = Qt.Edge.LeftEdge
_RIGHT = Qt.Edge.RightEdge
_TOP = Qt.Edge.TopEdge
_BOTTOM = Qt.Edge.BottomEdge
_LEFT_BUTTON = Qt.MouseButton.LeftButton


def _chrome_icon(kind: str) -> QIcon:
    icon = QIcon()
    for mode, color in ((QIcon.Mode.Normal, DIM), (QIcon.Mode.Active, ACCENT_PALE)):
        image = QPixmap(32, 32)
        image.setDevicePixelRatio(2)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.15))
        if kind == "minimize":
            painter.drawLine(4, 8, 12, 8)
        elif kind == "maximize":
            painter.drawRect(4, 4, 8, 8)
        elif kind == "restore":
            painter.drawLine(6, 3, 13, 3)
            painter.drawLine(13, 3, 13, 10)
            painter.drawRect(3, 6, 7, 7)
        else:
            painter.drawLine(4, 4, 12, 12)
            painter.drawLine(12, 4, 4, 12)
        painter.end()
        icon.addPixmap(image, mode)
    return icon


def resize_geometry(rect: QRect, delta: QPoint, edges: Qt.Edge,
                    min_width: int, min_height: int,
                    max_width: int, max_height: int) -> QRect:
    """Keep the edge opposite the drag anchored when clamping size."""
    x, y, width, height = rect.x(), rect.y(), rect.width(), rect.height()
    if edges & _LEFT:
        width = max(min_width, min(max_width, width - delta.x()))
        x = rect.x() + rect.width() - width
    elif edges & _RIGHT:
        width = max(min_width, min(max_width, width + delta.x()))
    if edges & _TOP:
        height = max(min_height, min(max_height, height - delta.y()))
        y = rect.y() + rect.height() - height
    elif edges & _BOTTOM:
        height = max(min_height, min(max_height, height + delta.y()))
    return QRect(x, y, width, height)


class _ResizeHandle(QWidget):
    """Invisible hit area, leaving resize cursors independent of page widgets."""
    def __init__(self, window: QWidget, edges: Qt.Edge, cursor: Qt.CursorShape):
        super().__init__(window)
        self.edges = edges
        self.setCursor(cursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._start: QPoint | None = None
        self._original = QRect()

    def mousePressEvent(self, event):  # noqa: N802 - Qt API
        if event.button() != _LEFT_BUTTON:
            return super().mousePressEvent(event)
        window = self.window()
        if window.isMaximized() or window.isFullScreen():
            return super().mousePressEvent(event)
        native = window.windowHandle()
        if native is None or not native.startSystemResize(self.edges):
            self._start = event.globalPosition().toPoint()
            self._original = window.geometry()
        event.accept()

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt API
        if self._start is None or not event.buttons() & _LEFT_BUTTON:
            self._start = None
            return super().mouseMoveEvent(event)
        window = self.window()
        minimum = window.minimumSize().expandedTo(window.minimumSizeHint())
        window.setGeometry(resize_geometry(
            self._original, event.globalPosition().toPoint() - self._start,
            self.edges, minimum.width(), minimum.height(),
            window.maximumWidth(), window.maximumHeight(),
        ))
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt API
        self._start = None
        super().mouseReleaseEvent(event)


class WindowChrome(QObject):
    """Attach in-app minimize/maximize/close buttons to a launcher toolbar.

    Construct once, before the main window is shown. Keep the returned object
    on the window. Only the toolbar's empty areas and named title/status labels
    are draggable, so game launch buttons and other content remain interactive.
    Other windows, dialogs and the existing closeEvent/tray handling are untouched.
    """
    EDGE_SIZE = 6

    def __init__(self, window: QWidget, toolbar: QWidget,
                 layout: QHBoxLayout, drag_widgets=()):
        super().__init__(window)
        self.window = window
        self._drag_widgets = (toolbar, *drag_widgets)
        self._press: QPoint | None = None
        self._drag_offset: QPoint | None = None
        self._using_native = False
        window.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)

        self.controls = QWidget(toolbar)
        self.controls.setObjectName("windowControls")
        controls = QHBoxLayout(self.controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(2)
        self.minimize_button = self._button("minimize", "Свернуть", window.showMinimized)
        self.maximize_button = self._button("maximize", "Развернуть", self.toggle_maximized)
        self.close_button = self._button("close", "Закрыть", window.close)
        for button in (self.minimize_button, self.maximize_button, self.close_button):
            controls.addWidget(button)
        layout.addWidget(self.controls)

        for widget in self._drag_widgets:
            widget.installEventFilter(self)
        self._handles = tuple(
            _ResizeHandle(window, edges, cursor)
            for edges, cursor in (
                (_LEFT, Qt.CursorShape.SizeHorCursor),
                (_RIGHT, Qt.CursorShape.SizeHorCursor),
                (_TOP, Qt.CursorShape.SizeVerCursor),
                (_BOTTOM, Qt.CursorShape.SizeVerCursor),
                (_TOP | _LEFT, Qt.CursorShape.SizeFDiagCursor),
                (_TOP | _RIGHT, Qt.CursorShape.SizeBDiagCursor),
                (_BOTTOM | _LEFT, Qt.CursorShape.SizeBDiagCursor),
                (_BOTTOM | _RIGHT, Qt.CursorShape.SizeFDiagCursor),
            )
        )
        window.installEventFilter(self)
        self._sync_state()

    def _button(self, kind, description, slot):
        button = QPushButton(self.controls)
        button.setObjectName("window" + kind.capitalize())
        button.setToolTip(description)
        button.setAccessibleName(description)
        button.setFixedSize(30, 30)
        button.setIcon(_chrome_icon(kind))
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        # Do not inherit the padded primary/utility button style: these are
        # quiet, compact chrome controls on the same launcher bar.
        hover_bg = DANGER if kind == "close" else CARD_HOVER
        hover_color = TEXT if kind == "close" else ACCENT_PALE
        button.setStyleSheet(f"""
            QPushButton {{ padding: 0; border: 1px solid transparent;
                border-radius: 5px; background: transparent; color: {DIM}; }}
            QPushButton:hover {{ background: {hover_bg}; color: {hover_color}; }}
            QPushButton:focus {{ border-color: {ACCENT_PALE}; }}
            QPushButton:pressed {{ background: {BORDER}; }}
        """)
        button.clicked.connect(slot)
        return button

    def toggle_maximized(self):
        if self.window.isMaximized():
            self.window.showNormal()
        else:
            self.window.showMaximized()
        self._sync_state()

    def _sync_state(self):
        maximized = self.window.isMaximized()
        self.maximize_button.setIcon(_chrome_icon("restore" if maximized else "maximize"))
        description = "Восстановить размер окна" if maximized else "Развернуть"
        self.maximize_button.setToolTip(description)
        self.maximize_button.setAccessibleName(description)
        self._position_handles()

    def _position_handles(self):
        w, h = self.window.width(), self.window.height()
        if (self.window.isMaximized() or self.window.isFullScreen()
                or self.window.isMinimized() or not self.window.isVisible()):
            for handle in self._handles:
                handle.hide()
            return
        e = min(self.EDGE_SIZE, w // 2, h // 2)
        rects = (
            QRect(0, e, e, h - 2*e), QRect(w-e, e, e, h-2*e),
            QRect(e, 0, w-2*e, e), QRect(e, h-e, w-2*e, e),
            QRect(0, 0, e, e), QRect(w-e, 0, e, e),
            QRect(0, h-e, e, e), QRect(w-e, h-e, e, e),
        )
        for handle, rect in zip(self._handles, rects):
            handle.setGeometry(rect)
            handle.show()
            handle.raise_()

    def eventFilter(self, watched, event):  # noqa: N802 - Qt API
        kind = event.type()
        if watched is self.window:
            if kind in (QEvent.Type.WindowStateChange, QEvent.Type.Show):
                self._sync_state()
            elif kind in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
                self._position_handles()
            return False
        if watched not in self._drag_widgets:
            return False
        if kind == QEvent.Type.MouseButtonDblClick and event.button() == _LEFT_BUTTON:
            self._press = self._drag_offset = None
            self._using_native = False
            self.toggle_maximized()
            return True
        if kind == QEvent.Type.MouseButtonPress and event.button() == _LEFT_BUTTON:
            self._press = event.globalPosition().toPoint()
            self._drag_offset = self._press - self.window.frameGeometry().topLeft()
            self._using_native = False
            return True
        if kind == QEvent.Type.MouseButtonRelease and event.button() == _LEFT_BUTTON:
            self._press = self._drag_offset = None
            self._using_native = False
            return True
        if kind != QEvent.Type.MouseMove or self._press is None:
            return False
        if not event.buttons() & _LEFT_BUTTON:
            self._press = self._drag_offset = None
            self._using_native = False
            return False
        point = event.globalPosition().toPoint()
        if self._using_native:
            return True
        if (point - self._press).manhattanLength() < QApplication.startDragDistance():
            return True
        # Let the operating system handle dragging, snapping and restoration.
        # If unsupported (e.g. offscreen test platform), move using Qt geometry.
        native = self.window.windowHandle()
        if native is not None and native.startSystemMove():
            self._using_native = True
            return True
        if self.window.isMaximized():
            ratio = max(0., min(1., self._drag_offset.x() / max(1, self.window.width())))
            self.window.showNormal()
            self._drag_offset.setX(round(self.window.width() * ratio))
        self.window.move(point - self._drag_offset)
        return True
