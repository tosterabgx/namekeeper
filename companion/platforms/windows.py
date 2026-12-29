import ctypes as c
import gc
import os
import subprocess
import sys
import time
import winreg
from _ctypes import COMError
from ctypes import wintypes as w
from pathlib import Path

import uiautomation as auto

from companion import apps
from companion.platforms.base import Box, Platform, Target, Unreadable, arrived

ROOT = Path(__file__).resolve().parents[2]
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "namekeeper"
LIMIT = 6000
ERRORS = (COMError, OSError, LookupError)
EDITORS = {"EditControl", "DocumentControl", "GroupControl"}
INLINE = {"TextControl", "HyperlinkControl"}
SKIPPED = {"EditControl", "ButtonControl", "MenuControl", "MenuBarControl", "MenuItemControl",
           "ToolBarControl", "ImageControl", "StatusBarControl", "ComboBoxControl", "TitleBarControl"}
user, kernel = c.windll.user32, c.windll.kernel32


def api(function, result, *args):
    function.restype, function.argtypes = result, args
    return function


foreground = api(user.GetForegroundWindow, w.HWND)
window_pid = api(user.GetWindowThreadProcessId, w.DWORD, w.HWND, c.POINTER(w.DWORD))
open_process = api(kernel.OpenProcess, w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
image_name = api(kernel.QueryFullProcessImageNameW, w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))
close = api(kernel.CloseHandle, w.BOOL, w.HANDLE)
bounds = api(c.windll.dwmapi.DwmGetWindowAttribute, c.c_long, w.HWND, w.DWORD, c.POINTER(w.RECT), w.DWORD)
style = api(user.GetWindowLongW, w.LONG, w.HWND, c.c_int)
key_state = api(user.GetAsyncKeyState, w.SHORT, c.c_int)


class Keyboard(c.Structure):
    _fields_ = [("vk", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", c.c_size_t)]


class InputData(c.Union):
    _fields_ = [("key", Keyboard), ("mouse", c.c_byte * (32 if c.sizeof(c.c_void_p) == 8 else 24))]


class Input(c.Structure):
    _fields_ = [("type", w.DWORD), ("data", InputData)]


send_input = api(user.SendInput, w.UINT, w.UINT, c.POINTER(Input), c.c_int)


def press_paste(replace=True):
    ctrl, a, v = 0x11, ord("A"), ord("V")
    keys = [(ctrl, 0), *([(a, 0), (a, 2)] if replace else []), (v, 0), (v, 2), (ctrl, 2)]
    events = (Input * len(keys))(*(Input(1, InputData(key=Keyboard(key, 0, flag))) for key, flag in keys))
    return send_input(len(events), events, c.sizeof(Input)) == len(events)


def pid_of(hwnd):
    pid = w.DWORD()
    window_pid(hwnd, c.byref(pid))
    return pid.value


def rect(r):
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def value_pattern(node):
    return node.GetPattern(auto.PatternId.ValuePattern)


def content(node):
    if node.IsPassword:
        return None
    try:
        pattern = node.GetPattern(auto.PatternId.TextPattern)
        if pattern:
            return pattern.DocumentRange.GetText(-1).rstrip("\r\n")
    except ERRORS:
        pass
    value = value_pattern(node)
    return value.Value.rstrip("\r\n") if value else None


def skipped(app, document):
    if document.IsPassword:
        return True
    value = value_pattern(document)
    return bool(value and app.skips(value.Value))


def check_documents(app, documents):
    end = time.monotonic() + 1.5
    for doc in documents:
        if time.monotonic() >= end or skipped(app, doc):
            return False
    return True


def editor(node, role):
    if role not in EDITORS or node.IsPassword:
        return False
    aria = node.AriaProperties.lower().split(";")
    if "multiline=false" in aria or "readonly=true" in aria:
        return False
    name = node.ClassName
    if "ProseMirror" in name.split():
        return True
    if "multiline=true" not in aria and name.lower() != "textarea":
        if role != "EditControl":
            return False
        hwnd = node.NativeWindowHandle
        if not (hwnd and style(hwnd, -16) & 4) and "\n" not in (content(node) or ""):
            return False
    value = value_pattern(node)
    if value and not value.IsReadOnly:
        return True
    pattern = node.GetPattern(auto.PatternId.TextPattern)
    return bool(pattern and pattern.DocumentRange.GetAttributeValue(auto.TextAttributeId.IsReadOnlyAttribute) is False)


def visible(node):
    if node.IsOffscreen or not node.IsEnabled:
        return None
    area = rect(node.BoundingRectangle)
    return area if area[2] > 0 and area[3] > 0 else None


class SkippedPage(Exception):
    pass


def walk(root, visit, leave=None, reverse=False):
    end, remaining = time.monotonic() + 1.5, LIMIT

    def descend(node, depth):
        nonlocal remaining
        if not remaining or depth >= 128 or time.monotonic() >= end:
            raise TimeoutError
        remaining -= 1
        role = node.ControlTypeName
        if not visit(node, role):
            return
        if time.monotonic() >= end:
            raise TimeoutError
        child = node.GetLastChildControl() if reverse else node.GetFirstChildControl()
        while child:
            descend(child, depth + 1)
            if not remaining or time.monotonic() >= end:
                raise TimeoutError
            child = child.GetPreviousSiblingControl() if reverse else child.GetNextSiblingControl()
        if leave:
            leave(role)

    try:
        descend(root, 0)
    except TimeoutError:
        return False
    return True


class Windows(Platform):
    def __init__(self, clipboard):
        super().__init__(clipboard)
        self.com = self.last = None
        self.found, self.looked, self.blank = {}, {}, set()

    def init(self):
        if self.com is None:
            self.com = auto.UIAutomationInitializerInThread()

    def close(self):
        self.found.clear()
        gc.collect()
        self.com = None

    def front(self):
        self.last = self.find_front()
        return self.last

    def find_front(self):
        hwnd = foreground()
        if not hwnd:
            return None
        pid = pid_of(hwnd)
        if pid == os.getpid():
            return self.last
        process = open_process(0x1000, False, pid)
        if not process:
            return None
        try:
            path = c.create_unicode_buffer(32768)
            size = w.DWORD(len(path))
            if not image_name(process, 0, path, c.byref(size)):
                return None
            app = apps.find("windows", os.path.basename(path.value))
        finally:
            close(process)
        if app:
            r = w.RECT()
            area = rect(r) if bounds(hwnd, 9, c.byref(r), c.sizeof(r)) == 0 else None
            return Target(app, pid, hwnd, area)

    def read(self, target):
        self.init()
        key = target.window, target.pid
        recent = time.monotonic() - self.looked.get(key, -1) < 0.6
        if key in self.found:
            node, documents = self.found[key]
            try:
                if not check_documents(target.app, documents):
                    return None
                if (recent or node.HasKeyboardFocus) and editor(node, node.ControlTypeName):
                    area = visible(node)
                    if area and (text := content(node)) is not None:
                        return Box(text, area, node)
            except ERRORS:
                pass
            self.found.pop(key)
        if recent:
            if key in self.blank:
                raise Unreadable
            return None
        self.blank.add(key)

        best, rank, page, documents = None, None, False, []

        def visit(node, role):
            nonlocal best, rank, page
            if role in ("DocumentControl", "EditControl"):
                page = True
            if node.IsPassword:
                return False
            if role == "DocumentControl":
                if skipped(target.app, node):
                    raise SkippedPage
                documents.append(node)
            if not editor(node, role):
                return True
            page = True
            area = visible(node)
            if area:
                score = node.HasKeyboardFocus, area[1]
                if rank is None or score > rank:
                    best, rank = node, score
            return False

        try:
            root = auto.ControlFromHandle(target.window)
            if not root:
                raise Unreadable
            complete = walk(root, visit, reverse=True)
            if best is not None and (text := content(best)) is not None:
                self.found[key] = best, documents
                self.blank.discard(key)
                return Box(text, rect(best.BoundingRectangle), best)
            if best is not None or not complete or not page:
                raise Unreadable
            self.blank.discard(key)
            return None
        except SkippedPage:
            self.blank.discard(key)
            return None
        except ERRORS:
            raise Unreadable from None
        finally:
            self.looked[key] = time.monotonic()

    def conversation(self, target):
        self.init()
        blocks, line = [], []

        def flush():
            text = "".join(line).strip()
            line.clear()
            if text:
                blocks.append(text)

        def visit(node, role):
            if node.IsPassword or role in SKIPPED or node.AriaRole in ("navigation", "complementary", "banner", "menu", "button"):
                return False
            if role == "DocumentControl" and skipped(target.app, node):
                raise SkippedPage
            if editor(node, role):
                return False
            if role == "TextControl":
                line.append(node.Name.replace("\ufffc", ""))
                return False
            if role not in INLINE:
                flush()
            return True

        def leave(role):
            if role not in INLINE:
                flush()

        try:
            root = auto.ControlFromHandle(target.window)
            if root:
                walk(root, visit, leave)
        except SkippedPage:
            return []
        except ERRORS:
            pass
        flush()
        return blocks

    def back(self, target):
        user.SetForegroundWindow(w.HWND(target.window))

    @staticmethod
    def ready(target, node):
        return (node.HasKeyboardFocus and not node.IsPassword and node.IsEnabled
                and foreground() == target.window and pid_of(target.window) == target.pid
                and not any(key_state(k) & 0x8000 for k in (0x10, 0x11, 0x12, 0x5B, 0x5C)))

    def paste_files(self, target, box):
        self.init()
        self.back(target)
        box.handle.SetFocus()
        time.sleep(0.1)
        return self.ready(target, box.handle) and press_paste(replace=False)

    def paste(self, target, box, text):
        self.init()
        node = box.handle
        cached, docs = self.found.get((target.window, target.pid), (None, ()))
        if cached is node and not check_documents(target.app, docs):
            return "manual"
        if not self.holds(text):
            return "changed"
        current = content(node)
        if current is None:
            return "manual"
        if current != box.text:
            return "changed"
        if self.ready(target, node) and press_paste():
            end = time.monotonic() + 1.5
            while time.monotonic() < end:
                current = content(node)
                if current is not None and arrived(current, text):
                    time.sleep(0.1)
                    return "done"
                time.sleep(0.03)
        return "manual"

    def autostart(self):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
                return bool(winreg.QueryValueEx(key, NAME)[0])
        except FileNotFoundError:
            return False

    def set_autostart(self, on):
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as key:
            if not on:
                try:
                    winreg.DeleteValue(key, NAME)
                except FileNotFoundError:
                    pass
                return
            command = [sys.executable]
            if not getattr(sys, "frozen", False):
                code = (f"import os,runpy,sys;root={str(ROOT)!r};os.chdir(root);sys.path.insert(0,root);"
                        "runpy.run_module('companion',run_name='__main__',alter_sys=True)")
                command = [str(Path(sys.executable).with_name("pythonw.exe")), "-c", code]
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command))
