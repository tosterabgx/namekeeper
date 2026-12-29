import multiprocessing

multiprocessing.freeze_support()  # must run before the other imports

import os
import signal
import sys
import time

if sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
    os.environ["QT_QPA_PLATFORM"] = "xcb"
os.environ["QT_NO_GLIB"] = "1"

from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtWidgets import QApplication

from companion import platforms, ui
from companion.guard import Guard
from companion.monitor import Monitor
from engine.mapping import VAULT


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(ui.NAME)
    app.setDesktopFileName(ui.NAME)
    app.setQuitOnLastWindowClosed(False)
    VAULT.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(VAULT.parent / "companion.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(100):
        return 0

    clipboard = ui.Clipboard()

    def make():
        companion.system = platforms.create(clipboard)
        return companion.system

    monitor = Monitor(Guard(), make)
    companion = ui.Companion(app, monitor, VAULT.parent / "companion.started")
    monitor.start()
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    tick = QTimer(interval=300, timeout=lambda: None)
    tick.start()
    code = app.exec()
    companion.popup.hide()
    monitor.running = False
    end = time.monotonic() + 5
    while not monitor.isFinished() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    clipboard.close()
    if monitor.stop():
        app.shutdown()
    lock.unlock()
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main())
