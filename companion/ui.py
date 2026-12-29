import html
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QMimeData, QObject, QPoint, QRect, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QColor, QDesktopServices, QGuiApplication, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFileDialog, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea, QSystemTrayIcon, QTextBrowser, QVBoxLayout, QWidget

from companion.guard import readable
from companion.platforms.base import PICK

NAME = "namekeeper"
HELD = "It was taken off the clipboard, so pasting won't attach it. It comes back when you leave this app."
ACCENT, WARNING, GOOD = "#5b5bd6", "#c2570c", "#18794e"
LIST_HEIGHT = 190
MARGIN = 6


def style(dark):
    card, text, soft, line, hover = ("#232329", "#f4f4f6", "#a5a5b0", "#3a3a43", "#33333b") if dark else ("#ffffff", "#1d1d22", "#6c6c78", "#dcdce3", "#f0f0f4")
    return f"""
    #card {{ background: {card}; border: 1px solid {line}; border-radius: 12px; }}
    QLabel {{ color: {text}; font-size: 13px; }}
    #title {{ font-weight: 600; }}
    #soft {{ color: {soft}; font-size: 12px; }}
    QPushButton {{ color: {text}; background: transparent; border: none; border-radius: 7px; padding: 6px 10px; font-size: 13px; }}
    QPushButton:hover {{ background: {hover}; }}
    #main {{ color: white; background: {ACCENT}; font-weight: 600; padding: 6px 14px; }}
    #main:hover {{ background: #4a4ac4; }}
    #page {{ background: {card}; }}
    QTextBrowser {{ background: {card}; color: {text}; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
    QScrollBar::handle:vertical {{ background: {line}; border-radius: 4px; min-height: 24px; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; }}
    #small {{ color: {soft}; font-size: 12px; padding: 3px 8px; }}
    QScrollArea, #rows {{ background: transparent; border: none; }}
    """


def is_dark():
    if sys.platform.startswith("linux"):
        from PySide6.QtDBus import QDBusConnection, QDBusInterface

        portal = QDBusInterface("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Settings", QDBusConnection.sessionBus())
        portal.setTimeout(300)
        answer = portal.call("ReadOne", "org.freedesktop.appearance", "color-scheme").arguments()
        scheme = answer[0].variant() if answer and hasattr(answer[0], "variant") else answer and answer[0]
        if scheme in (1, 2):
            return scheme == 1
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


def icon(color, mark=""):
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.Antialiasing)
    path = QPainterPath(QPoint(32, 4))
    path.lineTo(56, 13)
    path.lineTo(56, 31)
    path.cubicTo(56, 46, 46, 56, 32, 61)
    path.cubicTo(18, 56, 8, 46, 8, 31)
    path.lineTo(8, 13)
    path.closeSubpath()
    p.fillPath(path, QColor(color))
    p.setPen(QPen(QColor("white"), 6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if mark == "!":
        p.drawLine(32, 18, 32, 34)
        p.drawPoint(32, 46)
    else:
        p.drawPolyline([QPoint(21, 32), QPoint(29, 40), QPoint(44, 23)])
    p.end()
    return QIcon(pixmap)


class Clipboard(QObject):
    call = Signal(object)

    def __init__(self):
        super().__init__()
        self.closed = False
        self.call.connect(self._do, Qt.QueuedConnection)

    def close(self):
        self.closed = True

    def _ask(self, name, value=None):
        assert QThread.currentThread() is not self.thread()
        job = SimpleNamespace(name=name, value=value, answer=None, done=threading.Event(), dropped=False)
        self.call.emit(job)
        end = time.monotonic() + 3
        while not job.done.wait(0.05):
            if self.closed or time.monotonic() > end:
                job.dropped = True
                raise OSError("clipboard")
        return job.answer

    @Slot(object)
    def _do(self, job):
        if job.dropped:
            return
        try:
            job.answer = self._run(job.name, job.value)
        finally:
            job.done.set()

    def _run(self, name, value):
        board = QGuiApplication.clipboard()
        if name == "get":
            source, saved = board.mimeData(), {}
            for kind in source.formats() if source else []:
                saved[kind] = bytes(source.data(kind))
            return saved, source.imageData() if source and source.hasImage() else None
        data = QMimeData()
        if name == "text":
            return board.text()
        if name == "empty":
            source = board.mimeData()
            return not (source and source.formats())
        if name == "clear":
            board.clear()
            return
        if name == "files":
            source = board.mimeData()
            return [url.toLocalFile() for url in source.urls() if url.isLocalFile()] if source and source.hasUrls() else []
        if name == "set_files":
            data.setUrls([QUrl.fromLocalFile(str(path)) for path in value])
            board.setMimeData(data)
            return
        if name == "set":
            data.setText(value)
        else:
            for kind, content in value[0].items():
                data.setData(kind, content)
            if value[1] is not None:
                data.setImageData(value[1])
        data.setData('application/x-qt-windows-mime;value="ExcludeClipboardContentFromMonitorProcessing"', b"\0")
        board.setMimeData(data)

    def snapshot(self):
        return self._ask("get")

    def text(self):
        return self._ask("text")

    def empty(self):
        return self._ask("empty")

    def clear(self):
        self._ask("clear")

    def set(self, text):
        self._ask("set", text)

    def files(self):
        return self._ask("files")

    def set_files(self, paths):
        self._ask("set_files", paths)

    def restore(self, saved):
        self._ask("restore", saved)


class Popup(QWidget):
    pressed = Signal()
    clicked = Signal()

    def __init__(self):
        kind = Qt.Window if sys.platform.startswith("linux") else Qt.Tool
        super().__init__(None, kind | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus | Qt.BypassWindowManagerHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.place = self.window_place = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
        self.card = QFrame(objectName="card")
        outer.addWidget(self.card)
        self.body = None
        self.timer = QTimer(self, singleShot=True)

    def fill(self, title, color, buttons=(), rows=(), note="", seconds=0, pick="Ignore"):
        self.timer.stop()
        self.setStyleSheet(style(is_dark()))
        if self.card.layout():
            QWidget().setLayout(self.card.layout())
        for child in self.card.findChildren(QWidget):
            child.deleteLater()
        body = QVBoxLayout(self.card)
        body.setContentsMargins(12, 8, 8, 8)
        body.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        shield = QLabel()
        shield.setPixmap(icon(color, "!" if color == WARNING else "").pixmap(18, 18))
        top.addWidget(shield)
        top.addWidget(QLabel(title, objectName="title"))
        top.addSpacing(8)
        top.addStretch()
        for text, main, action in buttons:
            button = QPushButton(text, objectName="main" if main else "", clicked=lambda _=False, a=action: self.act(a))
            button.pressed.connect(self.pressed)
            button.setFocusPolicy(Qt.NoFocus)
            button.setCursor(Qt.PointingHandCursor)
            top.addWidget(button)
        body.addLayout(top)
        if note:
            body.addWidget(QLabel(note, objectName="soft"))
        if rows:
            holder = QWidget(objectName="rows")
            lines = QVBoxLayout(holder)
            lines.setContentsMargins(0, 0, 4, 0)
            lines.setSpacing(2)
        for label, value, action in rows:
            row = QHBoxLayout()
            row.addSpacing(24)
            kind = QLabel(label, objectName="soft")
            kind.setFixedWidth(62)
            row.addWidget(kind)
            value = value.replace("\n", " ")
            row.addWidget(QLabel(value if len(value) < 42 else value[:40] + "…", textFormat=Qt.PlainText))
            row.addStretch()
            ignore = QPushButton(pick, objectName="small", clicked=lambda _=False, a=action: self.act(a))
            ignore.pressed.connect(self.pressed)
            ignore.setFocusPolicy(Qt.NoFocus)
            row.addWidget(ignore)
            lines.addLayout(row)
        if rows:
            scroll = QScrollArea(widgetResizable=True, horizontalScrollBarPolicy=Qt.ScrollBarAlwaysOff)
            scroll.setFocusPolicy(Qt.NoFocus)
            scroll.setWidget(holder)
            body.addWidget(scroll)
        for widget in [self, *self.findChildren(QWidget)]:
            widget.ensurePolished()
            if widget is not self:
                widget.show() if widget.parent() is self.card else None
        if rows:
            need = holder.sizeHint()
            scroll.setMinimumWidth(need.width() + 14)
            scroll.setFixedHeight(min(need.height(), LIST_HEIGHT))
        self.hide()
        self.go(self.place)
        self.show()
        self.raise_()
        if seconds:
            self.timer.start(seconds * 1000)

    def act(self, action):
        action()
        self.clicked.emit()

    def go(self, place):
        self.place = place
        self.card.layout().activate()
        self.layout().invalidate()
        self.layout().activate()
        size = self.sizeHint()
        self.resize(size)
        if place:
            box = QRect(*[int(v / self.ratio(place)) for v in place])
            screen = QGuiApplication.screenAt(box.center()) or QGuiApplication.primaryScreen()
            area = screen.geometry()
            x, y = box.right() - size.width() + MARGIN, box.top() - size.height() - 6
            if y < area.top():
                y = box.bottom() + 6
        elif self.window_place:
            window = QRect(*[int(v / self.ratio(self.window_place)) for v in self.window_place])
            area = (QGuiApplication.screenAt(window.center()) or QGuiApplication.primaryScreen()).geometry()
            x, y = window.right() - size.width() - 12, window.top() + 56
        else:
            area = QGuiApplication.primaryScreen().availableGeometry()
            x, y = area.right() - size.width() - 12, area.bottom() - size.height() - 12
        self.move(max(area.left(), min(x, area.right() - size.width())), max(area.top(), min(y, area.bottom() - size.height())))

    @staticmethod
    def ratio(place):
        return QGuiApplication.primaryScreen().devicePixelRatio() if sys.platform == "win32" else 1


class Reply(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Window, objectName="page")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setWindowTitle("Reply with your real values")
        self.resize(560, 520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        layout.addWidget(QLabel("Only you see this. The AI app still has the placeholders.", objectName="soft"))
        self.view = QTextBrowser(openLinks=False)
        layout.addWidget(self.view)
        self.copy = QPushButton("Copy with real values", objectName="main", clicked=self.copy_text)
        layout.addWidget(self.copy, alignment=Qt.AlignRight)
        self.plain = ""

    def fill(self, blocks):
        dark = is_dark()
        self.setStyleSheet(style(dark))
        self.plain = "\n\n".join("".join(text for text, _ in parts) for parts in blocks)
        colors = {"restored": "#4cc38a" if dark else GOOD, "unresolved": "#ff9f5a" if dark else WARNING}
        page = []
        for parts in blocks:
            line = ""
            for text, kind in parts:
                text = html.escape(text).replace("\n", "<br>")
                line += f'<span style="color:{colors[kind]};font-weight:600">{text}</span>' if kind else text
            page.append(f"<p>{line}</p>")
        self.view.setHtml('<div style="font-size:14px">' + "".join(page) + "</div>")
        self.copy.setText("Copy with real values")

    def copy_text(self):
        QGuiApplication.clipboard().setText(self.plain)
        self.copy.setText("Copied")

    def closeEvent(self, event):
        self.view.clear()
        self.plain = ""
        super().closeEvent(event)


class Companion(QObject):
    def __init__(self, app, monitor, started):
        super().__init__()
        self.started, self.system = started, None
        self.app, self.monitor = app, monitor
        self.popup, self.window = Popup(), Reply()
        self.target, self.findings, self.open, self.has_reply, self.reply_closed = None, [], False, False, False

        self.files, self.copies, self.keep, self.file_target = [], [], False, None
        self.loose, self.swap, self.dialog, self.about_text = [], [], None, False
        self.originals, self.picked, self.sent_originals, self.folder = [], False, False, Path.home()

        self.menu = QMenu()
        self.state = QAction("Starting…", enabled=False)
        self.show_reply = QAction("Show reply with real values", triggered=lambda: monitor.ask("reply"))
        self.pick = QAction("Anonymize a file…", triggered=self.pick_file)
        self.pause = QAction("Pause", checkable=True, toggled=lambda on: monitor.ask("pause", on))
        self.login = QAction("Start with the computer", checkable=True)
        self.menu.addAction(self.state)
        self.menu.addSeparator()
        self.menu.addActions([self.pick, self.show_reply, self.pause, self.login])
        self.menu.addSeparator()
        self.menu.addAction("Quit", app.quit)
        self.tray = QSystemTrayIcon(icon(ACCENT))
        self.tray.setContextMenu(self.menu)
        self.tray.setToolTip(NAME)
        self.tray.show()

        self.popup.timer.timeout.connect(self.offer_reply)
        self.popup.pressed.connect(lambda: self.system and self.system.pressed())
        self.popup.clicked.connect(lambda: monitor.ask("back"))
        monitor.found.connect(self.on_found)
        monitor.clean.connect(self.on_clean)
        monitor.edited.connect(self.on_edited)
        monitor.moved.connect(self.on_moved)
        monitor.away.connect(self.on_away)
        monitor.failed.connect(self.on_failed)
        monitor.replaced.connect(self.on_replaced)
        monitor.not_undone.connect(self.on_not_undone)
        monitor.files.connect(self.on_files)
        monitor.copies.connect(self.on_copies)
        monitor.picker.connect(self.on_picker)
        monitor.loose.connect(self.on_loose)
        monitor.not_located.connect(self.on_not_located)
        monitor.attached.connect(self.on_attached)
        monitor.reply.connect(self.on_reply)
        monitor.reply_text.connect(self.on_reply_text)
        monitor.enabled.connect(self.on_enabled)
        monitor.status.connect(self.on_status)

    def on_status(self, text, wrong):
        if text == self.state.text():
            return
        if self.system and not self.login.property("ready"):
            self.first_start()
        self.state.setText(text)
        self.tray.setToolTip(f"{NAME}\n{text}")
        self.tray.setIcon(icon(WARNING, "!") if wrong else icon(ACCENT))

    def first_start(self):
        self.login.setProperty("ready", True)
        if not self.started.exists():
            self.system.set_autostart(True)
            self.started.touch()
            self.tray.showMessage(NAME, "I'll pop up when a message to an AI app has private values in it.", icon(ACCENT))
        self.login.setChecked(self.system.autostart())
        self.login.toggled.connect(self.system.set_autostart)

    def on_found(self, target, findings, place):
        if [f.id for f in findings] != [f.id for f in self.findings]:
            self.open = self.open and bool(self.findings)
        self.target, self.findings, self.popup.place, self.popup.window_place = target, findings, place, target.rect
        self.draw()

    def pick_file(self, _=False, target=None, instead=False):
        kinds = "Documents (*.txt *.docx *.pdf)"
        self.dialog = QFileDialog(None, PICK, str(self.folder), f"All files (*);;{kinds}" if instead else kinds)
        self.dialog.setFileMode(QFileDialog.ExistingFiles)
        self.dialog.setOption(QFileDialog.DontUseNativeDialog, sys.platform.startswith("linux"))
        self.dialog.filesSelected.connect(lambda paths: self.on_picked(paths, target, instead))
        self.dialog.open()
        QTimer.singleShot(150, lambda: self.system and self.system.raise_dialog())

    def on_picker(self, target):
        if self.dialog and self.dialog.isVisible():
            self.dialog.raise_()
            return
        self.pick_file(target=target, instead=True)

    def on_picked(self, paths, target, instead):
        self.folder = Path(paths[0]).parent
        if any(map(readable, paths)) or not instead:
            self.start_files(paths, target)
            self.keep = self.keep or instead
            return
        self.files, self.copies, self.file_target, self.keep, self.picked = paths, [], target, True, True
        self.offer_files()

    def on_loose(self, target, names, place):
        self.loose, self.file_target = names, target
        if self.copies or self.keep or self.popup.timer.isActive():
            return
        if names:
            self.popup.place, self.popup.window_place = place, target.rect
        self.offer_reply()

    def offer_loose(self):
        n, name = len(self.loose), self.loose[0]
        name = name if len(name) < 46 else name[:32] + "…" + name[-12:]
        title = "This file isn't anonymized" if n == 1 else f"{n} files aren't anonymized"
        if any(map(readable, self.loose)):
            buttons = [("Anonymize it" if n == 1 else "Anonymize them", True, self.start_swap)]
            note = "Don't send it yet. It may already have been uploaded." if n == 1 else "Don't send them yet. They may already have been uploaded."
        else:
            buttons, note = [], "It can't be checked. Only .txt, .docx and .pdf files can be anonymized."
        self.popup.fill(title, WARNING, [*buttons, ("✕", False, self.close_loose)], note=f"{name}\n{note}" if n == 1 else note)

    def close_loose(self):
        self.loose = []
        self.offer_reply()

    def start_swap(self):
        self.swap = [name for name in self.loose if readable(name)]
        self.loose, self.files = [name for name in self.loose if not readable(name)], []
        self.popup.fill("Anonymizing…", ACCENT, note="This can take a moment.")
        self.monitor.ask("locate", self.swap, self.file_target)

    def on_not_located(self, target, places):
        self.keep = True
        if places:
            rows = []
            for path in places:
                folder = str(Path(path).parent).replace(str(Path.home()), "~", 1)
                folder = folder if len(folder) < 42 else "…" + folder[-39:]
                rows.append((f"{max(1, round(Path(path).stat().st_size / 1024))} KB", folder, lambda path=path: self.start_files([path], target)))
            self.popup.fill("Which file did you attach?", ACCENT, [("Another one", False, lambda: self.pick_file(target=target)), ("✕", False, self.close_files)], rows, note="There are different files with this name.", pick="This one")
            return
        self.popup.fill("Which file is it?", ACCENT, [("Choose it", True, lambda: self.pick_file(target=target)), ("✕", False, self.close_files)], note="It wasn't found on this computer.")

    def on_files(self, target, paths, place):
        if not paths and (self.picked or self.keep):
            return
        self.picked = False
        self.files, self.copies = paths, []
        self.file_target = target
        if not self.findings and not self.popup.timer.isActive():
            self.popup.place, self.popup.window_place = place, target.rect
            self.offer_reply()

    def offer_files(self):
        n = sum(map(readable, self.files))
        if n:
            self.popup.fill(
                "You copied a file" if n == 1 else f"You copied {n} files",
                ACCENT,
                [("Anonymize it" if n == 1 else "Anonymize them", True, lambda: self.start_files(self.files, self.file_target)), *self.original_button(self.files), ("✕", False, self.close_files)],
                note=HELD if self.holding() else "Files aren't checked when you attach them. Attach an anonymized copy instead.",
            )
        else:
            note = "Only .txt, .docx and .pdf files can be anonymized."
            if self.holding() and not self.picked:
                note += "\n" + HELD
            title = "This file can't be checked" if self.picked else "The copied file can't be checked"
            self.popup.fill(title, WARNING, [*self.original_button(self.files), ("✕", False, self.close_files)], note=note)

    def holding(self):
        return bool(self.system and self.system.holds_files)

    def original_button(self, paths):
        if not paths or not self.file_target or not self.holding():
            return []
        return [("Attach original" if len(paths) == 1 else "Attach originals", False, lambda: self.attach_originals(paths))]

    def attach_originals(self, paths):
        self.monitor.ask("attach_originals", paths, self.file_target)
        self.files, self.originals, self.picked, self.sent_originals = [], [], False, True

    def close_files(self):
        self.monitor.ask("settle", self.files)
        self.files, self.copies, self.keep, self.swap = [], [], False, []
        self.originals, self.picked = [], False
        self.offer_reply()

    def start_files(self, paths, target):
        self.originals = [] if self.swap else paths
        self.files, self.keep, self.picked = [], target is None or bool(self.swap), False
        self.popup.fill("Anonymizing…", ACCENT, note="This can take a moment.")
        self.monitor.ask("files", paths, target)

    def on_copies(self, target, copies, failed):
        self.file_target, self.copies = target, copies
        self.offer_copies(failed)

    def offer_copies(self, failed=0):
        if not self.copies:
            self.popup.fill("Not anonymized", WARNING, [*self.original_button(self.originals), ("✕", False, self.close_files)], note="No text could be read. The file may be empty, damaged or locked with a password.")
            return
        count, left, pictures, scans = (sum(getattr(c, k) for c in self.copies) for k in ("count", "left", "images", "scans"))
        notes = [f"Saved as {', '.join(c.path.name for c in self.copies)}"]
        if left:
            notes.append(f"{left} value{'s are' if left > 1 else ' is'} still in it. Don't send it before you have looked.")
        if pictures:
            notes.append(f"{pictures} picture{'s are' if pictures > 1 else ' is'} not checked: text in {'them' if pictures > 1 else 'it'} stays visible.")
        if scans:
            notes.append(f"{scans} scanned page{'s' * (scans != 1)} read. Coloured stamps and signatures were removed. Some values, black stamps and handwriting can stay visible.")
        if failed:
            notes.append(f"{failed} file{'s' if failed > 1 else ''} could not be anonymized and {'are' if failed > 1 else 'is'} left out.")
        risky = bool(left or pictures or scans or failed)
        self.popup.fill(
            f"{count} value{'s' * (count != 1)} hidden",
            WARNING if risky else GOOD,
            [("Look at it", risky, self.look_at_copies), ("Swap it" if self.swap else "Attach" if self.file_target else "Copy", not risky, self.attach_copies), ("✕", False, self.close_files)],
            note="\n".join(notes),
        )

    def look_at_copies(self):
        for copy in self.copies:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(copy.path)))

    def attach_copies(self):
        self.monitor.ask("attach", [c.path for c in self.copies], self.file_target, self.swap)
        self.copies, self.swap = [], []

    def on_attached(self, result):
        self.keep, self.about_text = result == "manual", False
        original, self.sent_originals = self.sent_originals, False
        if result == "done":
            note = "It isn't anonymized." if original else "Check that it shows up in the chat, then send it yourself."
            self.popup.fill("Original attached" if original else "Copy attached", WARNING if original else GOOD, note=note, seconds=6)
        elif result == "kept":
            self.popup.fill("Remove the original file", WARNING, [("OK", True, self.close_files)], note="It is still attached. Remove it before you send the message.")
        else:
            self.popup.fill("The original is on the clipboard" if original else "The copy is on the clipboard", ACCENT, [("✕", False, self.close_files)], note="Click the message box and press " + ("⌘V." if sys.platform == "darwin" else "Ctrl+V."))

    def draw(self):
        n = len(self.findings)
        self.popup.fill(
            f"{n} private value{'s' * (n != 1)} found",
            ACCENT,
            [("Anonymize", True, self.anonymize), ("Hide list" if self.open else "Show", False, self.toggle), ("✕", False, self.dismiss)],
            [(f.label, f.value, lambda f=f: self.ignore(f)) for f in self.findings] if self.open else [],
            note="The attached file isn't anonymized either." if self.loose else "",
        )

    def toggle(self):
        self.open = not self.open
        self.draw()

    def anonymize(self):
        self.monitor.ask("anonymize", self.target)

    def dismiss(self):
        self.findings, self.open = [], False
        self.monitor.ask("dismiss")
        self.offer_reply()

    def ignore(self, finding):
        self.monitor.ask("ignore", finding)
        self.findings = [f for f in self.findings if f != finding]
        if self.findings:
            self.draw()
        else:
            self.popup.hide()

    def on_clean(self):
        self.findings, self.open = [], False
        if not self.popup.timer.isActive():
            self.offer_reply()

    def on_edited(self):
        if self.popup.timer.isActive() and self.about_text:
            self.popup.timer.stop()
            self.offer_reply()

    def on_moved(self, place):
        self.popup.go(place) if self.popup.isVisible() else setattr(self.popup, "place", place)

    def on_away(self):
        self.findings, self.open, self.has_reply = [], False, False
        self.files, self.loose = self.files if self.picked else [], []
        if self.keep:
            return
        self.copies = []
        self.popup.place = None
        self.popup.hide()

    def on_replaced(self, result, count):
        self.open, self.about_text = False, True
        if result == "done":
            self.findings = []
            self.popup.fill(f"{count} value{'s' * (count != 1)} anonymized", GOOD, [("Undo", False, self.undo)], note="Look it over, then send it yourself.", seconds=5)
        elif result == "changed":
            self.popup.fill("Not anonymized yet", WARNING, [("Try again", True, self.anonymize), ("✕", False, self.dismiss)], note="The message was still changing. Pause typing for a moment.")
        elif result == "manual":
            self.popup.fill("Not replaced yet", WARNING, [("✕", False, self.dismiss)], note="The anonymized text is copied. Click the message, press Ctrl+A, then Ctrl+V.")
        elif result == "error":
            self.popup.fill("Not anonymized", WARNING, [("Try again", True, self.anonymize), ("✕", False, self.dismiss)], note="Your real values are still in the message.")

    def undo(self):
        self.monitor.ask("undo")
        self.popup.hide()

    def on_not_undone(self):
        self.popup.fill("Not undone", WARNING, [("✕", False, self.popup.hide)], note="The message changed or could not be reached.", seconds=5)

    def on_reply(self, there):
        self.has_reply = there
        if not there:
            self.reply_closed = False
        if not self.findings and not self.popup.timer.isActive():
            self.offer_reply()

    def offer_reply(self):
        if self.copies:
            self.offer_copies()
        elif self.findings:
            self.draw()
        elif self.loose:
            self.offer_loose()
        elif self.files:
            self.offer_files()
        elif self.has_reply and not self.reply_closed:
            self.popup.fill("Real values are hidden here", GOOD, [("Show them", True, self.ask_reply), ("✕", False, self.close_reply)])
        else:
            self.popup.hide()

    def ask_reply(self):
        self.close_reply()
        self.monitor.ask("reply")

    def close_reply(self):
        self.reply_closed = True
        self.popup.hide()

    def on_reply_text(self, blocks):
        self.window.fill(blocks)
        self.window.show()
        self.window.raise_()

    def on_failed(self, target, message, fixable, place):
        self.findings, self.popup.place, self.popup.window_place = [], place, target and target.rect
        buttons = [("Turn on", True, lambda: self.monitor.ask("enable", target.app))] if fixable else []
        self.popup.fill("Not checked", WARNING, buttons + [("✕", False, self.popup.hide)], note=message)

    def on_enabled(self, message):
        self.popup.fill("Almost done", ACCENT, [("OK", True, self.popup.hide)], note=message)
