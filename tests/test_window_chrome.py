"""Launcher window controls behave like normal application chrome."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                             QMainWindow, QPushButton, QVBoxLayout, QWidget)

from dlmm.ui.window_chrome import WindowChrome, resize_geometry


class WindowChromeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["chrome-tests"])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        class TrayWindow(QMainWindow):
            # In production the existing closeEvent decides whether to hide in tray.
            close_requested = False

            def closeEvent(self, event):  # noqa: N802 - Qt API
                self.close_requested = True
                event.ignore()
                self.hide()

        self.window = TrayWindow()
        self.window.resize(700, 500)
        self.window.setMinimumSize(320, 240)
        self.window.setWindowTitle("Deadlock Mod Manager")
        root = QWidget()
        page = QVBoxLayout(root)
        self.toolbar = QFrame()
        row = QHBoxLayout(self.toolbar)
        title = QLabel("DEADLOCK / STEAM")
        row.addWidget(title, 1)
        self.launch = QPushButton("Играть с модами")
        row.addWidget(self.launch)
        self.chrome = WindowChrome(self.window, self.toolbar, row, (title,))
        page.addWidget(self.toolbar)
        page.addWidget(QWidget(), 1)
        self.window.setCentralWidget(root)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()

    def test_controls_frameless_and_preserve_close_handler(self):
        self.assertTrue(self.window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertEqual(self.window.windowTitle(), "Deadlock Mod Manager")
        self.assertTrue(self.chrome.controls.isVisible())
        QTest.mouseClick(self.chrome.close_button, Qt.MouseButton.LeftButton)
        self.assertTrue(self.window.close_requested)
        self.assertFalse(self.window.isVisible())

    def test_minimize_and_restored_state(self):
        QTest.mouseClick(self.chrome.minimize_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(self.window.isMinimized())
        self.window.showNormal()
        self.app.processEvents()
        self.assertFalse(self.window.isMinimized())

    def test_maximize_button_updates_restore_state_and_resizing(self):
        self.assertTrue(all(h.isVisible() for h in self.chrome._handles))
        QTest.mouseClick(self.chrome.maximize_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(self.window.isMaximized())
        self.assertEqual(self.chrome.maximize_button.accessibleName(),
                         "Восстановить размер окна")
        self.assertTrue(all(not h.isVisible() for h in self.chrome._handles))
        QTest.mouseClick(self.chrome.maximize_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(self.window.isMaximized())
        self.assertEqual(self.chrome.maximize_button.accessibleName(), "Развернуть")
        self.assertTrue(all(h.isVisible() for h in self.chrome._handles))

    def test_double_click_toolbar_only_not_launch_action(self):
        called = []
        self.launch.clicked.connect(lambda: called.append(True))
        QTest.mouseClick(self.launch, Qt.MouseButton.LeftButton)
        self.assertEqual(called, [True])
        self.assertFalse(self.window.isMaximized())
        QTest.mouseDClick(self.toolbar, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
        self.app.processEvents()
        self.assertTrue(self.window.isMaximized())
        QTest.mouseDClick(self.toolbar, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
        self.app.processEvents()
        self.assertFalse(self.window.isMaximized())

    def test_resize_handles_cover_each_edge_and_corner(self):
        w, h = self.window.width(), self.window.height()
        e = self.chrome.EDGE_SIZE
        expected = [QRect(0, e, e, h-2*e), QRect(w-e, e, e, h-2*e),
                    QRect(e, 0, w-2*e, e), QRect(e, h-e, w-2*e, e),
                    QRect(0, 0, e, e), QRect(w-e, 0, e, e),
                    QRect(0, h-e, e, e), QRect(w-e, h-e, e, e)]
        self.assertEqual([x.geometry() for x in self.chrome._handles], expected)

    def _pointer_event(self, widget, kind, pos, button, buttons):
        local = widget.mapFromGlobal(pos)
        QApplication.sendEvent(widget, QMouseEvent(kind, QPointF(local), QPointF(pos),
            button, buttons, Qt.KeyboardModifier.NoModifier))

    def test_drag_toolbar_moves_window_on_offscreen_backend(self):
        start = self.toolbar.mapToGlobal(QPoint(15, 15))
        original = self.window.pos()
        left = Qt.MouseButton.LeftButton
        self._pointer_event(self.toolbar, QEvent.Type.MouseButtonPress, start, left, left)
        self._pointer_event(self.toolbar, QEvent.Type.MouseMove, start + QPoint(40, 35),
                            Qt.MouseButton.NoButton, left)
        self._pointer_event(self.toolbar, QEvent.Type.MouseButtonRelease,
                            start + QPoint(40, 35), left, Qt.MouseButton.NoButton)
        self.assertEqual(self.window.pos(), original + QPoint(40, 35))

    def test_drag_corner_resizes_window_on_offscreen_backend(self):
        corner = self.chrome._handles[-1]
        start = corner.mapToGlobal(QPoint(2, 2))
        original = self.window.size()
        left = Qt.MouseButton.LeftButton
        self._pointer_event(corner, QEvent.Type.MouseButtonPress, start, left, left)
        self._pointer_event(corner, QEvent.Type.MouseMove, start + QPoint(55, 40),
                            Qt.MouseButton.NoButton, left)
        self._pointer_event(corner, QEvent.Type.MouseButtonRelease,
                            start + QPoint(55, 40), left, Qt.MouseButton.NoButton)
        self.assertEqual(self.window.width(), original.width() + 55)
        self.assertEqual(self.window.height(), original.height() + 40)

    def test_manual_resize_clamps_without_detaching_opposite_edge(self):
        rect = QRect(50, 60, 700, 500)
        resized = resize_geometry(rect, QPoint(900, 600),
                                  Qt.Edge.LeftEdge | Qt.Edge.TopEdge,
                                  320, 240, 1000, 800)
        self.assertEqual(resized, QRect(430, 320, 320, 240))
        resized = resize_geometry(rect, QPoint(900, 600),
                                  Qt.Edge.RightEdge | Qt.Edge.BottomEdge,
                                  320, 240, 1000, 800)
        self.assertEqual(resized, QRect(50, 60, 1000, 800))
