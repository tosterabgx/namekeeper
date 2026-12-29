import os
import plistlib
import sys
import time
from pathlib import Path

import ApplicationServices as AX
import Quartz as CG
import objc
from AppKit import NSRunningApplication, NSWorkspace

from companion import apps
from companion.platforms.base import Box, Platform, Target, Unreadable, arrived

ROOT = Path(__file__).resolve().parents[2]
AGENT = Path.home() / "Library/LaunchAgents/com.namekeeper.companion.plist"
LIMIT = 6000
INLINE = {"AXStaticText", "AXLink", "AXInlineTextBox"}
SKIPPED = {"AXTextField", "AXTextArea", "AXButton", "AXPopUpButton", "AXMenu",
           "AXMenuBar", "AXMenuItem", "AXToolBar", "AXImage", "AXComboBox", "AXCheckBox"}
LANDMARKS = {"AXLandmarkNavigation", "AXLandmarkComplementary", "AXLandmarkBanner"}
MODIFIERS = (CG.kCGEventFlagMaskCommand | CG.kCGEventFlagMaskControl |
             CG.kCGEventFlagMaskAlternate | CG.kCGEventFlagMaskShift | CG.kCGEventFlagMaskSecondaryFn)


def attr(node, name):
    if node is not None:
        error, value = AX.AXUIElementCopyAttributeValue(node, name, None)
        if not error:
            return value


def rect(node):
    position, size = attr(node, "AXPosition"), attr(node, "AXSize")
    if position is None or size is None:
        return None
    ok, p = AX.AXValueGetValue(position, AX.kAXValueCGPointType, None)
    valid, s = AX.AXValueGetValue(size, AX.kAXValueCGSizeType, None)
    if ok and valid:
        return (*p, *s)


def active():
    options = CG.kCGWindowListOptionOnScreenOnly | CG.kCGWindowListExcludeDesktopElements
    for info in CG.CGWindowListCopyWindowInfo(options, CG.kCGNullWindowID) or ():
        if info.get(CG.kCGWindowLayer) == 0 and info.get(CG.kCGWindowAlpha, 1) > 0:
            return NSRunningApplication.runningApplicationWithProcessIdentifier_(info[CG.kCGWindowOwnerPID])
    return NSWorkspace.sharedWorkspace().frontmostApplication()


def skipped(app, node):
    url = attr(node, "AXURL")
    return app.skips(str(url) if url else "")


def area(node):
    return attr(node, "AXRole") == "AXTextArea" and attr(node, "AXSubrole") != "AXSecureTextField"


def visible(node, window):
    if attr(node, "AXHidden") or attr(node, "AXVisible") == 0:
        return None
    bounds = rect(node)
    if not bounds:
        return None
    x, y, w, h = bounds
    if w <= 0 or h <= 0:
        return None
    if window:
        left, top, width, height = window
        if x >= left + width or y >= top + height or x + w <= left or y + h <= top:
            return None
    return bounds


def belongs(target, node):
    end = time.monotonic() + 1.5
    for _ in range(128):
        if node is None or time.monotonic() >= end:
            break
        if node == target.window:
            return True
        if attr(node, "AXRole") == "AXWebArea" and skipped(target.app, node):
            break
        node = attr(node, "AXParent")
    return False


def walk(window, conversation=False):
    end = time.monotonic() + 1.5
    stack = [(window, False)]
    count = 0
    while stack and count < LIMIT and time.monotonic() < end:
        node, closing = stack.pop()
        if closing:
            yield None, None, False
            continue
        count += 1
        role = attr(node, "AXRole")
        subrole = attr(node, "AXSubrole")
        if subrole == "AXSecureTextField" or attr(node, "AXHidden"):
            continue
        if conversation and (role in SKIPPED or subrole in LANDMARKS):
            continue
        children = () if role in SKIPPED else attr(node, "AXChildren") or ()
        yield node, role, bool(children)
        if conversation and role not in INLINE:
            stack.append((node, True))
        for i in reversed(range(min(len(children), LIMIT - count - len(stack)))):
            stack.append((children[i], False))
    if stack:
        yield None, "incomplete", False


def press(pid, key):
    for down in (True, False):
        event = CG.CGEventCreateKeyboardEvent(None, key, down)
        CG.CGEventSetFlags(event, CG.kCGEventFlagMaskCommand)
        CG.CGEventPostToPid(pid, event)


class Mac(Platform):
    def __init__(self, clipboard):
        super().__init__(clipboard)
        AX.AXUIElementSetMessagingTimeout(AX.AXUIElementCreateSystemWide(), 0.2)
        self.last = None
        self.found = {}
        self.looked, self.blank = {}, set()

    def front(self):
        self.last = self.find_front()
        return self.last

    def back(self, target):
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(target.pid)
        if app:
            app.activateWithOptions_(2)

    def find_front(self):
        with objc.autorelease_pool():
            running = active()
            if running and running.processIdentifier() == os.getpid():
                return self.last
            app = running and apps.find("mac", running.bundleIdentifier())
            if not app:
                return None
            pid = running.processIdentifier()
            window = attr(AX.AXUIElementCreateApplication(pid), "AXFocusedWindow") if AX.AXIsProcessTrusted() else None
            return Target(app, pid, window, rect(window))

    def read(self, target):
        if not AX.AXIsProcessTrusted():
            raise Unreadable
        with objc.autorelease_pool():
            root = AX.AXUIElementCreateApplication(target.pid)
            AX.AXUIElementSetAttributeValue(root, "AXManualAccessibility", True)
            if target.window is None or attr(root, "AXFocusedWindow") != target.window:
                raise Unreadable
            target.rect = rect(target.window)
            focused = attr(root, "AXFocusedUIElement")
            cached = self.found.pop(target.pid, None)
            for node in (focused, cached):
                if area(node) and (bounds := visible(node, target.rect)) and belongs(target, node):
                    if box := self.box(target, node, bounds):
                        return box
            if time.monotonic() - self.looked.get(target.pid, -1) < 0.6:
                if target.pid in self.blank:
                    raise Unreadable
                return None
            self.blank.add(target.pid)
            try:
                box = self.search(target, focused)
                self.blank.discard(target.pid)
                return box
            finally:
                self.looked[target.pid] = time.monotonic()

    def search(self, target, focused):
        exposed, complete = False, True
        best = None
        for node, role, children in walk(target.window):
            if role == "incomplete":
                complete = False
                break
            if children or node != target.window and role:
                exposed = True
            if role == "AXWebArea" and skipped(target.app, node):
                return None
            if role == "AXTextArea" and (bounds := visible(node, target.rect)):
                rank = (node == focused, bounds[1])
                if best is None or rank > best[0]:
                    best = rank, node, bounds
        box = best and self.box(target, best[1], best[2])
        if not box and (best or not exposed or not complete):
            raise Unreadable
        return box

    def box(self, target, node, bounds):
        value = attr(node, "AXValue") if area(node) else None
        if isinstance(value, str):
            self.found[target.pid] = node
            return Box(value.rstrip("\n"), bounds, node)

    def conversation(self, target):
        if not AX.AXIsProcessTrusted() or target.window is None:
            return []
        blocks, line = [], []
        with objc.autorelease_pool():
            for node, role, children in walk(target.window, conversation=True):
                if role == "incomplete":
                    break
                if role == "AXWebArea" and skipped(target.app, node):
                    return []
                if role not in INLINE and line:
                    if text := "".join(line).strip():
                        blocks.append(text)
                    line.clear()
                if not children and role in INLINE:
                    value = attr(node, "AXValue")
                    if isinstance(value, str):
                        line.append(value.replace("\ufffc", ""))
        if text := "".join(line).strip():
            blocks.append(text)
        return blocks

    def ready(self, target, node):
        now = self.front()
        return (now and now.pid == target.pid and now.window == target.window
                and attr(AX.AXUIElementCreateApplication(target.pid), "AXFocusedUIElement") == node
                and area(node)
                and not (CG.CGEventSourceFlagsState(CG.kCGEventSourceStateCombinedSessionState) & MODIFIERS))

    def paste_files(self, target, box):
        self.back(target)
        time.sleep(0.2)
        with objc.autorelease_pool():
            if not self.ready(target, box.handle):
                return False
            press(target.pid, 0x09)
        return True

    def paste(self, target, box, text):
        node = box.handle
        with objc.autorelease_pool():
            if not belongs(target, node):
                return "manual"
            if not self.holds(text):
                return "changed"
            value = attr(node, "AXValue") if area(node) else None
            if not isinstance(value, str):
                return "manual"
            if value.rstrip("\n") != box.text:
                return "changed"
            for key in (0x00, 0x09):
                if not self.ready(target, node):
                    return "manual"
                press(target.pid, key)
            end = time.monotonic() + 1.5
            while time.monotonic() < end and area(node):
                value = attr(node, "AXValue")
                if isinstance(value, str) and arrived(value, text):
                    time.sleep(0.1)
                    return "done"
                time.sleep(0.03)
        return "manual"

    def can_enable(self, app):
        return not AX.AXIsProcessTrusted()

    def enable(self, app):
        AX.AXIsProcessTrustedWithOptions({AX.kAXTrustedCheckOptionPrompt: True})
        return "Allow namekeeper under System Settings > Privacy & Security > Accessibility."

    def autostart(self):
        return AGENT.exists()

    def set_autostart(self, on):
        if not on:
            AGENT.unlink(missing_ok=True)
            return
        args = [sys.executable]
        config = {"Label": AGENT.stem, "ProgramArguments": args, "RunAtLoad": True}
        if not getattr(sys, "frozen", False):
            args.extend(["-m", "companion"])
            config["WorkingDirectory"] = str(ROOT)
        AGENT.parent.mkdir(parents=True, exist_ok=True)
        AGENT.write_bytes(plistlib.dumps(config))
