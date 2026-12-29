import queue
import sys
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from companion.guard import locate, readable
from companion.platforms.base import Unreadable, same

EVERY = 0.25
REST = 0.25
PAUSE = 0.4
LONGEST = 1.5
PATIENCE = 4
REPLY_EVERY = 2.5
BLINK = 0.4
FILES_EVERY = 1


class Monitor(QThread):
    found = Signal(object, list, object)
    clean = Signal()
    edited = Signal()
    moved = Signal(object)
    away = Signal()
    failed = Signal(object, str, bool, object)
    replaced = Signal(str, int)
    not_undone = Signal()
    files = Signal(object, list, object)
    copies = Signal(object, list, int)
    attached = Signal(str)
    picker = Signal(object)
    loose = Signal(object, list, object)
    not_located = Signal(object, list)
    reply = Signal(bool)
    reply_text = Signal(list)
    enabled = Signal(str)
    status = Signal(str, bool)

    def __init__(self, guard, make_platform):
        super().__init__()
        self.guard, self.make_platform = guard, make_platform
        self.commands = queue.Queue()
        self.running, self.paused = True, False
        self.target = self.box = self.undo = self.seat = None
        self.findings, self.dismissed = [], set()
        self.text = self.checked = None
        self.changed = self.checked_at = self.reply_at = 0
        self.trouble_since = self.gone_since = None
        self.sent, self.shown = "", None
        self.showing_reply = False
        self.offered, self.settled, self.files_at = [], set(), 0
        self.attachments, self.attachments_at = [], 0
        self.held = self.allowed = None
        self.boxless, self.trusted = {}, {}

    def ask(self, name, *args):
        self.commands.put((name, args))

    def stop(self):
        self.running = False
        return self.wait(1000)

    def run(self):
        try:
            self.status.emit("Starting…", False)
            self.guard.load()
            self.platform = self.make_platform()
            self.platform.watch_pickers(self.guards, self.picker.emit)
        except Exception as e:
            print("namekeeper could not start:", type(e).__name__, file=sys.stderr)
            self.status.emit("Not checking: namekeeper could not start", True)
            self.failed.emit(None, "namekeeper could not start. Your messages are not checked.", False, None)
            return
        self.status.emit("Ready", False)
        try:
            self.watch()
        finally:
            try:
                self.release()
            except Exception as e:
                print("namekeeper:", type(e).__name__, file=sys.stderr)
            self.box = self.target = self.undo = self.seat = None
            self.platform.close()

    def watch(self):
        while self.running:
            try:
                name, args = self.commands.get(timeout=EVERY)
            except queue.Empty:
                name = None
            try:
                if name:
                    getattr(self, "do_" + name)(*args)
                elif not self.paused:
                    self.look()
            except Exception as e:
                print("namekeeper:", type(e).__name__, file=sys.stderr)
                self.trouble("This message could not be checked.")

    def place(self):
        return self.box.rect if self.box and self.box.rect else None

    def trouble(self, message, wait=0.0):
        now = time.monotonic()
        self.trouble_since = self.trouble_since or now
        if now - self.trouble_since < wait or self.shown == message:
            return
        self.shown, self.checked = message, None
        name = self.target.app.name if self.target else "the AI app"
        fixable = bool(self.target and isinstance(self.box, type(None)) and self.platform.can_enable(self.target.app))
        self.status.emit(f"{name}: not checked", True)
        self.failed.emit(self.target, message, fixable, self.place())

    def look(self):
        target = self.platform.front()
        if target is None:
            self.gone_since = self.gone_since or time.monotonic()
            if self.target and time.monotonic() - self.gone_since > BLINK:
                self.target = self.box = self.text = self.checked = self.shown = self.trouble_since = self.undo = None
                self.showing_reply = False
                self.offered, self.files_at, self.attachments = [], 0, []
                self.release()
                self.away.emit()
                self.status.emit("Ready", False)
            return
        self.gone_since = None
        if self.target and (self.target.pid, self.target.window) != (target.pid, target.window):
            self.box = self.text = self.checked = self.shown = self.trouble_since = None
            self.away.emit()
        self.target = target
        if self.seat != (target.pid, target.window):
            self.seat = target.pid, target.window
            self.undo = None
            self.dismissed.clear()
        before = self.place()
        if time.monotonic() - self.files_at > FILES_EVERY:
            self.look_for_files()
        try:
            self.box = self.platform.read(target)
        except Unreadable:
            if self.box:
                self.undo = None
                self.edited.emit()
            self.box = None
            self.boxless.pop(self.seat, None)
            self.hold()
            self.trouble(f"{target.app.name} can't be read, so your messages are not checked.", PATIENCE)
            return
        if self.box is None:
            self.boxless.setdefault(self.seat, time.monotonic())
            if not self.guards(target):
                self.release()
            if self.text is not None or self.shown:
                self.text = self.checked = self.shown = self.undo = None
                self.edited.emit()
                self.clean.emit()
            self.trouble_since = None
            self.status.emit(f"{target.app.name}: no message box on this screen", False)
        else:
            self.trouble_since = None
            self.boxless.pop(self.seat, None)
            self.hold()
            self.check(before)
        if time.monotonic() - self.attachments_at > FILES_EVERY:
            self.look_for_attachments()
        if time.monotonic() - self.reply_at > REPLY_EVERY:
            self.look_for_reply()

    def check(self, before):
        now, text = time.monotonic(), self.box.text
        if text != self.text:
            self.text, self.changed, self.undo = text, now, None
            self.edited.emit()
            if not text.strip():
                self.dismissed.clear()
        if text != self.checked and (now - self.changed >= PAUSE or now - self.checked_at >= LONGEST or not text.strip()):
            self.checked_at = now
            self.findings = [f for f in self.guard.check(text) if f.id not in self.dismissed] if text.strip() else []
            self.checked, self.shown, self.trouble_since = text, None, None
            self.status.emit(f"{self.target.app.name}: checking messages", False)
            if self.findings:
                self.found.emit(self.target, self.findings, self.place())
            else:
                self.clean.emit()
        elif self.place() != before:
            self.moved.emit(self.place())

    def guards(self, target):
        since = self.boxless.get((target.pid, target.window))
        return not self.paused and (since is None or time.monotonic() - since < 1)

    def copied(self):
        return [p for p in self.platform.clipboard.files() if Path(p).is_file()]

    def hold(self):
        if self.held or not self.offered or not self.platform.holds_files:
            return
        paths = self.copied()
        if paths == self.offered:
            saved = self.platform.clipboard.snapshot()
            self.platform.clipboard.clear()
            self.held = paths, saved

    def release(self):
        if not self.held:
            return
        (paths, saved), self.held = self.held, None
        self.settled.discard(tuple(paths))
        if self.platform.clipboard.empty():
            self.platform.clipboard.restore(saved)

    def look_for_files(self):
        self.files_at = time.monotonic()
        try:
            if self.held and self.platform.clipboard.empty():
                paths = self.held[0]
            else:
                paths, self.held = self.copied(), None
        except Exception:
            return
        if tuple(paths) == self.allowed:
            paths = []
        elif paths:
            self.allowed = None
            if self.platform.holds_files and not self.held and self.guards(self.target):
                self.settled.discard(tuple(paths))
        if tuple(paths) not in self.settled:
            self.settled.clear()
        elif paths:
            paths = []
        if all(".redacted" in Path(p).name for p in paths):
            paths = []
        if paths != self.offered:
            self.offered = paths
            self.files.emit(self.target, paths, self.place())

    def look_for_attachments(self):
        self.attachments_at = time.monotonic()
        names = self.platform.attachments(self.target, self.box) if self.box else []
        for name in list(self.trusted):
            if name in names:
                self.trusted[name] = True
            elif self.trusted[name]:
                del self.trusted[name]
        names = [n for n in names if ".redacted" not in n and n not in self.trusted]
        if names != self.attachments:
            self.attachments = names
            self.loose.emit(self.target, names, self.place())

    def look_for_reply(self):
        self.reply_at = time.monotonic()
        blocks = self.platform.conversation(self.target)
        there = self.guard.has_known(blocks)
        if there != self.showing_reply:
            self.showing_reply = there
            self.reply.emit(there)
        return blocks

    def after_message(self, blocks):
        first = last = None
        sent = "".join(self.sent.split())
        for i, block in enumerate(blocks):
            if self.guard.has_known([block]):
                first = i if first is None else first
                if sent and "".join(block.split()) in sent:
                    last = i
        if last is not None:
            while last + 1 < len(blocks) and "".join(blocks[last + 1].split()) in sent:
                last += 1
            if last + 1 < len(blocks):
                return blocks[last + 1 :]
        return blocks[first or 0 :]

    def do_anonymize(self, target=None):
        if not self.target or target and (target.pid, target.window) != self.seat:
            return
        count = 0
        try:
            result, count = self.anonymize()
        except Exception as e:
            print("namekeeper:", type(e).__name__, file=sys.stderr)
            result = "error"
        if result != "done":
            self.checked = None if result == "changed" else self.checked
        self.replaced.emit(result, count)

    def rested(self, limit=3):
        end, box, since = time.monotonic() + limit, None, 0
        while time.monotonic() < end:
            now = self.platform.read(self.target)
            if now is None:
                return None
            if box is None or now.text != box.text:
                since = time.monotonic()
            elif time.monotonic() - since >= REST:
                return now
            box = now
            time.sleep(0.03)
        return None

    def anonymize(self):
        for _ in range(3):
            box = self.rested()
            if box is None:
                return "changed", 0
            chosen = [f for f in self.guard.check(box.text) if f.id not in self.dismissed]
            if not chosen:
                return "changed", 0
            new = self.guard.anonymize(box.text, chosen)
            result = self.platform.replace(self.target, box, new)
            if result != "changed":
                break
        if result == "done":
            self.box = self.platform.read(self.target) or box
            self.findings, self.sent = [], new
            left = {f.id for f in self.guard.check(new)} & {f.id for f in chosen}
            if same(self.box.text, new) and not left:
                self.text = self.checked = self.box.text
                self.undo = self.box.text, box.text, [f.id for f in chosen]
            else:
                self.text = self.checked = None
        return result, len(chosen)

    def do_undo(self):
        if not self.undo or not self.target:
            return
        new, old, ids = self.undo
        self.undo = None
        try:
            box = self.platform.read(self.target)
            done = box and box.text == new and self.platform.replace(self.target, box, old, leave=False) == "done"
        except Exception as e:
            print("namekeeper:", type(e).__name__, file=sys.stderr)
            done = False
        if done:
            self.dismissed.update(ids)
        else:
            self.not_undone.emit()

    def do_files(self, paths, target=None):
        self.do_settle(paths)
        copies = []
        for path in filter(readable, paths):
            try:
                copies.append(self.guard.anonymize_file(path))
            except Exception as e:
                print("namekeeper:", type(e).__name__, file=sys.stderr)
        self.settled.add(tuple(str(c.path) for c in copies))
        self.copies.emit(target, copies, len(paths) - len(copies))

    def do_locate(self, names, target):
        places = [locate(name) for name in names]
        if all(len(found) == 1 for found in places):
            self.do_files([found[0] for found in places], target)
        else:
            self.not_located.emit(target, places[0] if len(names) == 1 else [])

    def do_attach(self, paths, target=None, remove=()):
        here = target and self.box and (target.pid, target.window) == self.seat
        removed = all([bool(here) and self.platform.detach(target, self.box, name) for name in remove])
        done = self.platform.attach(self.target if here else None, self.box, paths)
        if done and remove:
            end, names = time.monotonic() + 6, {Path(p).name for p in paths}
            while not (done := names <= set(self.platform.attachments(target, self.box))) and time.monotonic() < end:
                time.sleep(0.2)
        self.attached.emit("kept" if not removed else "done" if done else "manual")

    def do_attach_originals(self, paths, target=None):
        paths = [str(Path(path)) for path in paths]
        self.held, self.allowed, self.offered = None, tuple(paths), []
        self.trusted.update({Path(path).name: False for path in paths})
        self.do_attach(paths, target)

    def do_settle(self, paths):
        self.settled.add(tuple(paths))
        self.offered = []

    def do_back(self):
        if self.target:
            self.platform.back(self.target)

    def do_dismiss(self):
        self.dismissed.update(f.id for f in self.findings)
        self.findings = []

    def do_ignore(self, finding):
        self.guard.ignored.add(finding.id)
        self.findings = [f for f in self.findings if f.id != finding.id]
        if not self.findings:
            self.clean.emit()

    def do_reply(self):
        if self.target:
            blocks = self.after_message(self.look_for_reply())
            self.reply_text.emit([self.guard.restore(b) for b in blocks])

    def do_enable(self, app):
        self.enabled.emit(self.platform.enable(app))

    def do_pause(self, on):
        self.paused = on
        self.release()
        self.offered, self.files_at = [], 0
        self.target = self.box = self.text = self.checked = self.shown = None
        self.away.emit()
        self.status.emit("Paused: messages are not checked" if on else "Ready", on)
