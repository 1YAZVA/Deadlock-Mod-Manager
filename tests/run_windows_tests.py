"""One Qt application per test process, as in normal app execution."""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The script lives in tests/, but the discovered test modules import dlmm.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import qInstallMessageHandler
from PyQt6.QtWidgets import QApplication


def qt_message(_kind, _context, message):
    # Preserve diagnostic messages from native Qt even when a test terminates.
    if message != "This plugin does not support propagateSizeHints()":
        print(f"Qt: {message}", file=sys.stderr, flush=True)


def main():
    qInstallMessageHandler(qt_message)
    # Construct once and retain the reference; repeated destruction/recreation
    # of QApplication can crash the Windows platform plugin.
    app = QApplication.instance() or QApplication(["dlmm-tests"])
    app.setQuitOnLastWindowClosed(False)
    suite = unittest.defaultTestLoader.discover(str(Path(__file__).parent))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
