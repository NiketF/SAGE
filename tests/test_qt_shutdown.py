"""Regression check for closing the Qt window after a scheduled job fires."""

import unittest
from unittest.mock import patch

try:
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid
except ImportError:
    QApplication = None


@unittest.skipIf(QApplication is None, "Qt is an optional dependency")
class QtShutdownTests(unittest.TestCase):
    def test_close_after_refresh_timer_was_disposed(self):
        from sage.ui.application import SageController
        from sage.ui.qt_application import QtApplication

        with patch.dict("os.environ", {"QT_QPA_PLATFORM": "offscreen"}):
            app = QApplication.instance() or QApplication([])
        with patch.object(SageController, "_warm_ai"), patch.object(SageController, "_load_volumes"):
            window = QtApplication()
        timer = QTimer(window)
        timer.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(isValid(timer))
        window._drive_refresh_job = timer
        self.assertTrue(window.close())
        self.assertTrue(window._closed)
        app.processEvents()

