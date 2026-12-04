# -*- coding: utf-8 -*-
"""Тёмная системная рамка окна Windows.

Windows 11 по умолчанию рисует заголовок окна светлым, из-за чего над
тёмным интерфейсом появляется белая полоса. Здесь заголовок и рамка
перекрашиваются через DWM API (Windows 10 1809+ / Windows 11), при этом
системные кнопки «свернуть / развернуть / закрыть» остаются рабочими.
"""
from __future__ import annotations

import ctypes
import sys

from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QWidget

# Атрибуты DWMWINDOWATTRIBUTE
DWMWA_USE_IMMERSIVE_DARK_MODE = 20   # Windows 10 1809+ и Windows 11
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

CAPTION = "#121614"
TEXT = "#e8e6e0"
BORDER = "#2a332f"


def _colorref(hex_color: str) -> int:
    """'#RRGGBB' -> COLORREF (0x00BBGGRR), как ждёт DWM."""
    value = hex_color.lstrip("#")
    red, green, blue = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return blue << 16 | green << 8 | red


def apply_dark_title_bar(widget: QWidget) -> bool:
    """Перекрашивает системный заголовок окна. True — если получилось."""
    if sys.platform != "win32":
        return False
    try:
        hwnd = int(widget.winId())
        if not hwnd:
            return False
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long

        handle = ctypes.c_void_p(hwnd)

        def set_attr(attribute: int, value: int) -> int:
            data = ctypes.c_uint(value)
            return dwm.DwmSetWindowAttribute(
                handle, attribute, ctypes.byref(data), ctypes.sizeof(data)
            )

        enabled = set_attr(DWMWA_USE_IMMERSIVE_DARK_MODE, 1)
        if enabled != 0:
            # Старые сборки Windows 10 знали только недокументированный атрибут 19.
            enabled = set_attr(DWMWA_USE_IMMERSIVE_DARK_MODE_OLD, 1)

        # Цвета доступны на Windows 11; на Windows 10 вызовы просто вернут ошибку.
        set_attr(DWMWA_CAPTION_COLOR, _colorref(CAPTION))
        set_attr(DWMWA_TEXT_COLOR, _colorref(TEXT))
        set_attr(DWMWA_BORDER_COLOR, _colorref(BORDER))
        return enabled == 0
    except Exception:  # noqa: BLE001 — оформление не должно ронять приложение
        return False


class DarkTitleBarFilter(QObject):
    """Применяет тёмный заголовок ко всем окнам приложения при их показе."""

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt API)
        if event.type() == QEvent.Type.Show and isinstance(obj, QWidget):
            if obj.isWindow():
                apply_dark_title_bar(obj)
        return super().eventFilter(obj, event)
