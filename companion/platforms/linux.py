import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import unquote, urlsplit

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib

from companion import apps
from companion.platforms.base import PICK, Box, Platform, Target, Unreadable, arrived

ROOT = Path(__file__).resolve().parents[2]
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
FILE_NAME = re.compile(r"[^\n/\\]{1,250}\.[A-Za-z][A-Za-z0-9]{1,4}")
UNIT = CONFIG / "systemd" / "user" / "namekeeper.service"
DESKTOP = CONFIG / "autostart" / "namekeeper.desktop"
FLAG = "--force-renderer-accessibility"
CHILD = "\ufffc"
STATE = Atspi.StateType
INLINE = {"static", "text", "link", "label", "inline"}
SKIPPED = {"entry", "password text", "push button", "button", "toggle button", "menu", "menu bar", "menu item", "tool bar", "image", "status bar", "combo box"}
LIMIT = 6000
PICKERS = {"open file", "open files", "открытие файла", "открытие файлов", "открыть файл", "открыть файлы"}


def run(*command, **options):
    return subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, **options)


def children(node):
    for i in range(node.get_child_count()):
        child = node.get_child_at_index(i)
        if child:
            yield child


def content(node):
    text = Atspi.Text.get_text(node, 0, -1) or ""
    if CHILD not in text:
        return text
    out, i = [], 0
    for char in text:
        if char != CHILD:
            out.append(char)
            continue
        child = node.get_child_at_index(i)
        i += 1
        if child is None:
            raise Unreadable
        if child.get_role_name() != "password text":
            out.append(content(child))
            if child.get_role_name() not in INLINE and not out[-1].endswith("\n"):
                out.append("\n")
    return "".join(out)


def message(node):
    return content(node).removesuffix("\n")


class Hyprland:
    def __init__(self):
        base = Path(os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid()))
        self.path = base / "hypr" / os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "-") / ".socket.sock"
        self.events_path = self.path.with_name(".socket2.sock")

    def ask(self, request):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(1)
            s.connect(str(self.path))
            s.sendall(request.encode())
            parts = []
            while part := s.recv(65536):
                parts.append(part)
        return b"".join(parts).decode()

    def go(self, window):
        if self.active().get("address") == window:
            return
        mouse = json.loads(self.ask("j/cursorpos"))
        if self.ask('dispatch hl.dsp.focus({window="address:%s"})' % window).strip() != "ok":
            self.ask("dispatch focuswindow address:" + window)
        if self.ask("dispatch hl.dsp.cursor.move({x=%d,y=%d})" % (mouse["x"], mouse["y"])).strip() != "ok":
            self.ask("dispatch movecursor %d %d" % (mouse["x"], mouse["y"]))

    def keep_focus(self, xwayland):
        self.ask('eval hl.window_rule({name="namekeeper",match={class="^namekeeper$",title="negative:^%s$"},no_follow_mouse=true,no_initial_focus=true,no_focus=%s})' % (PICK, str(xwayland).lower()))

    def events(self):
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(str(self.events_path))
            with s.makefile("rb") as lines:
                for line in lines:
                    yield line.decode(errors="replace").rstrip("\n").partition(">>")[::2]

    def window(self, address):
        return next((w for w in json.loads(self.ask("j/clients")) if w["address"] == address), None)

    def close(self, window):
        answer = self.ask('dispatch hl.dsp.window.close({window="address:%s"})' % window)
        if answer.strip() != "ok":
            answer = self.ask("dispatch closewindow address:" + window)
        return answer.strip() == "ok"

    def active(self):
        return json.loads(self.ask("j/activewindow") or "{}")

    def press(self, window, mods, key):
        answer = self.ask('dispatch hl.dsp.send_shortcut({mods="%s",key="%s",window="address:%s"})' % (mods, key, window))
        if answer.strip() != "ok":
            answer = self.ask("dispatch sendshortcut %s,%s,address:%s" % (mods, key, window))
        return answer.strip() == "ok"


class XKeys:
    def __init__(self):
        self.x, self.test = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXtst.so.6")
        self.x.XOpenDisplay.restype = ctypes.c_void_p
        self.x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x.XStringToKeysym.restype = ctypes.c_ulong
        self.x.XStringToKeysym.argtypes = [ctypes.c_char_p]
        self.x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.x.XKeysymToKeycode.restype = ctypes.c_ubyte
        self.x.XFlush.argtypes = [ctypes.c_void_p]
        self.test.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.display = self.x.XOpenDisplay(None)
        if not self.display:
            raise OSError("no X display")

    def press(self, *names):
        codes = [self.x.XKeysymToKeycode(self.display, self.x.XStringToKeysym(n.encode())) for n in names]
        if not all(codes):
            return False
        for code in codes:
            self.test.XTestFakeKeyEvent(self.display, code, 1, 0)
        for code in reversed(codes):
            self.test.XTestFakeKeyEvent(self.display, code, 0, 0)
        self.x.XFlush(self.display)
        return True


class WaylandClipboard:
    def snapshot(self):
        types = subprocess.run(["wl-paste", "-l"], capture_output=True, text=True, timeout=3).stdout.split("\n")
        types = [t for t in types if t]
        if not types:
            return None
        text = next((t for t in types if t.startswith("text/plain") or t in ("UTF8_STRING", "STRING")), None)
        files = next((t for t in types if t == "text/uri-list"), None)
        kind = files or text or types[0]
        return kind, subprocess.run(["wl-paste", "-n", "-t", kind], capture_output=True, timeout=3).stdout

    def text(self):
        return subprocess.run(["wl-paste", "-n"], capture_output=True, timeout=3).stdout.decode(errors="replace")

    def files(self):
        types = subprocess.run(["wl-paste", "-l"], capture_output=True, text=True, timeout=3).stdout.split("\n")
        if "text/uri-list" not in types:
            return []
        uris = subprocess.run(["wl-paste", "-n", "-t", "text/uri-list"], capture_output=True, text=True, timeout=3).stdout.split()
        return [unquote(urlsplit(uri).path) for uri in uris if uri.startswith("file://")]

    def set_files(self, paths):
        uris = "".join(Path(path).as_uri() + "\r\n" for path in paths)
        if run("wl-copy", "-t", "text/uri-list", input=uris.encode()).returncode:
            raise OSError("wl-copy")

    def empty(self):
        return not subprocess.run(["wl-paste", "-l"], capture_output=True, timeout=3).stdout.strip()

    def clear(self):
        if run("wl-copy", "--clear").returncode:
            raise OSError("wl-copy")

    def set(self, text):
        if run("wl-copy", "--sensitive", input=text.encode()).returncode:
            raise OSError("wl-copy")

    def restore(self, saved):
        if saved is None:
            run("wl-copy", "--clear")
        elif saved[0].startswith("text/plain") or saved[0] in ("UTF8_STRING", "STRING"):
            run("wl-copy", "--sensitive", input=saved[1])
        else:
            run("wl-copy", "--sensitive", "-t", saved[0], input=saved[1])


class Linux(Platform):
    holds_files = True

    def __init__(self, clipboard):
        self.wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        self.hyprland = Hyprland() if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") else None
        super().__init__(WaylandClipboard() if self.wayland and shutil.which("wl-copy") else clipboard)
        self.keys = self.last = None
        self.over_xwayland = False
        self.found = {}
        self.looked, self.blank = {}, set()
        self.turn_on()
        if self.hyprland:
            self.hyprland.keep_focus(False)
        Atspi.init()
        Atspi.set_timeout(800, 2000)

    @staticmethod
    def turn_on():
        run("busctl", "--user", "set-property", "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Status", "IsEnabled", "b", "true")

    def app_of(self, pid):
        try:
            return apps.find("linux", os.path.basename(os.readlink(f"/proc/{pid}/exe")).removesuffix(" (deleted)"))
        except OSError:
            return None

    def front(self):
        self.last = self.find_front()
        return self.last

    def back(self, target):
        if self.hyprland:
            self.hyprland.go(target.window)

    def raise_dialog(self):
        if self.hyprland:
            try:
                window = next((w for w in json.loads(self.hyprland.ask("j/clients")) if w["pid"] == os.getpid() and w["title"] == PICK), None)
                if window:
                    self.hyprland.go(window["address"])
            except (OSError, ValueError):
                pass

    def pressed(self):
        last = self.last
        if self.hyprland and last:
            try:
                self.hyprland.go(last.window)
            except (OSError, ValueError):
                pass

    def find_front(self):
        if self.hyprland:
            window = self.hyprland.active()
            if window.get("pid") == os.getpid():
                return self.last
            app = self.app_of(window.get("pid", 0))
            if app and window["xwayland"] != self.over_xwayland:
                self.over_xwayland = window["xwayland"]
                self.hyprland.keep_focus(self.over_xwayland)
            return self.target(window)
        for root in children(Atspi.get_desktop(0)):
            try:
                own = root.get_process_id() == os.getpid()
                app = self.app_of(root.get_process_id())
                if not app and not own:
                    continue
                for frame in children(root):
                    if frame.get_state_set().contains(STATE.ACTIVE):
                        if own:
                            return self.last
                        rect = None
                        if not self.wayland:
                            e = frame.get_extents(Atspi.CoordType.SCREEN)
                            rect = (e.x, e.y, e.width, e.height)
                        return Target(app, root.get_process_id(), None, rect)
            except GLib.Error:
                continue
        return None

    def target(self, window):
        app = self.app_of(window.get("pid", 0))
        return Target(app, window["pid"], window["address"], (*window["at"], *window["size"])) if app else None

    def watch_pickers(self, wanted, opened):
        if self.hyprland:
            threading.Thread(target=self.follow_pickers, args=(wanted, opened), daemon=True).start()

    def follow_pickers(self, wanted, opened):
        while True:
            try:
                front = self.target(self.hyprland.active())
                for name, data in self.hyprland.events():
                    if name == "activewindowv2" and data:
                        window = self.hyprland.window("0x" + data)
                        if window and window["pid"] != os.getpid() and "portal" not in window["class"].lower():
                            front = self.target(window)
                    elif name == "openwindow" and data.split(",", 3)[-1].strip().lower() in PICKERS:
                        window = self.hyprland.window("0x" + data.split(",", 1)[0])
                        if not window:
                            continue
                        portal = "portal" in window["class"].lower()
                        if front and (portal or window["pid"] == front.pid) and wanted(front) and self.hyprland.close(window["address"]):
                            opened(front)
            except Exception as e:
                print("namekeeper: file dialogs:", type(e).__name__, file=sys.stderr)
            time.sleep(1)

    def root(self, pid):
        for root in children(Atspi.get_desktop(0)):
            try:
                if root.get_process_id() == pid:
                    root.clear_cache()
                    return root
            except GLib.Error:
                continue
        raise Unreadable

    def window(self, pid):
        root = self.root(pid)
        states = [(f, f.get_state_set()) for f in children(root)]
        for frame, state in states:
            if state.contains(STATE.ACTIVE):
                return frame
        if sum(state.contains(STATE.SHOWING) for _, state in states) > 1:
            raise Unreadable
        return root

    def search(self, pid):
        queue, best, page, failed = [self.window(pid)], None, False, False
        for node in queue:
            if len(queue) > LIMIT and best is None:
                raise Unreadable
            try:
                role = node.get_role_name()
                if role == "password text":
                    continue
                states = node.get_state_set()
                if role == "document web":
                    page = page or node.get_child_count() > 0
                    url = Atspi.Document.get_document_attribute_value(node, "DocURL")
                    app = self.app_of(pid)
                    if app and app.skips(url):
                        return None, True
                if role == "entry" and states.contains(STATE.EDITABLE):
                    e = node.get_extents(Atspi.CoordType.WINDOW)
                    if states.contains(STATE.MULTI_LINE) and e.width > 0 and (best is None or e.y > best[0]):
                        best = (e.y, node)
                    continue
                queue.extend(children(node))
            except GLib.Error:
                failed = True
        return best and best[1], page and not failed

    def read(self, target):
        while GLib.MainContext.default().iteration(False):
            pass
        key = target.pid, target.window
        node = self.found.get(key)
        try:
            if node and time.monotonic() - self.looked.get(key, 0) < 3:
                states = node.get_state_set()
                if node.get_role_name() == "entry" and states.contains(STATE.EDITABLE) and states.contains(STATE.SHOWING):
                    return self.box(target, node)
        except GLib.Error:
            pass
        if self.found.pop(key, None) is None and time.monotonic() - self.looked.get(key, 0) < 0.6:
            if key in self.blank:
                raise Unreadable
            return None
        self.looked[key] = time.monotonic()
        self.blank.add(key)
        node, page = self.search(target.pid)
        if node or page:
            self.blank.discard(key)
        if node is None:
            if page:
                return None
            raise Unreadable
        self.found[key] = node
        try:
            return self.box(target, node)
        except GLib.Error:
            raise Unreadable from None

    def box(self, target, node):
        text = message(node)
        rect = None
        if target.rect:
            e = node.get_extents(Atspi.CoordType.WINDOW)
            rect = (target.rect[0] + e.x, target.rect[1] + e.y, e.width, e.height)
        return Box(text, rect, node)

    def attached(self, box):
        while GLib.MainContext.default().iteration(False):
            pass
        area, nodes = box.handle, []
        for level in range(1, 5):
            area = area.get_parent()
            if not area:
                break
            around, small = [area], True
            for node in around:
                if node.get_role_name() != "entry":
                    around.extend(children(node))
                if len(around) > 150:
                    small = False
                    break
            if not small:
                break
            nodes = around
            names = [(node, node.get_name() or "") for node in nodes if node.get_role_name() != "entry"]
            files = {name for _, name in names if FILE_NAME.fullmatch(name)}
            files = {f for f in files if not any(f != other and other in f for other in files)}
            found = {}
            for file in files:
                remove = [n for n, name in names if file in name and name != file and n.get_role_name() in ("button", "push button")]
                if remove or level <= 2:
                    found[file] = remove[0] if remove else None
            if found:
                return found
        return {}

    def attachments(self, target, box):
        try:
            return sorted(self.attached(box))
        except GLib.Error:
            return []

    def detach(self, target, box, name):
        try:
            button = self.attached(box).get(name)
            if not button or not Atspi.Action.do_action(button, 0):
                return False
        except GLib.Error:
            return False
        end = time.monotonic() + 2
        while time.monotonic() < end:
            time.sleep(0.05)
            try:
                if name not in self.attached(box):
                    return True
            except GLib.Error:
                continue
        return False

    def conversation(self, target):
        blocks, line, count = [], [], 0

        def flush():
            text = "".join(line).strip()
            line.clear()
            if text:
                blocks.append(text)

        def walk(node):
            nonlocal count
            count += 1
            if count > LIMIT:
                return
            role = node.get_role_name()
            if role in SKIPPED or role == "landmark" and (node.get_attributes() or {}).get("xml-roles") in ("navigation", "complementary", "banner"):
                return
            block = role not in INLINE
            if block:
                flush()
            nested = list(children(node))
            if nested:
                for child in nested:
                    walk(child)
            elif not block or "Text" in node.get_interfaces():
                line.append((Atspi.Text.get_text(node, 0, -1) or "").replace(CHILD, ""))
            if block:
                flush()

        try:
            walk(self.window(target.pid))
        except (GLib.Error, Unreadable):
            return []
        return blocks

    def press(self, target, mods, key):
        if self.hyprland:
            return self.hyprland.press(target.window, mods, key)
        if self.wayland and shutil.which("wtype") and run("wtype", "-M", mods.lower(), "-k", key, "-m", mods.lower()).returncode == 0:
            return True
        try:
            self.keys = self.keys or XKeys()
            return self.keys.press("Control_L", key)
        except OSError:
            return False

    def focus(self, target, box):
        self.back(target)
        if not box.handle.get_state_set().contains(STATE.FOCUSED):
            Atspi.Component.grab_focus(box.handle)
        end = time.monotonic() + 0.5
        while not self.ready(target, box) and time.monotonic() < end:
            time.sleep(0.02)
        return self.ready(target, box)

    def paste_files(self, target, box):
        return self.focus(target, box) and self.press(target, "CTRL", "v")

    def paste(self, target, box, text):
        self.focus(target, box)
        if not self.holds(text):
            return "changed"
        ready = self.ready(target, box)
        if message(box.handle) != box.text:
            return "changed"
        if ready and self.press(target, "CTRL", "a") and self.press(target, "CTRL", "v"):
            end = time.monotonic() + 1.5
            while time.monotonic() < end:
                if arrived(content(box.handle), text):
                    time.sleep(0.1)
                    return "done"
                time.sleep(0.03)
        return "manual"

    def ready(self, target, box):
        now = self.find_front()
        return bool(now and (now.pid, now.window) == (target.pid, target.window) and box.handle.get_state_set().contains(STATE.FOCUSED))

    def can_enable(self, app):
        return bool(app.linux_flags)

    def enable(self, app):
        path = CONFIG / app.linux_flags
        old = path.read_text() if path.exists() else ""
        if FLAG not in old.split():
            path.write_text(old + ("" if not old or old.endswith("\n") else "\n") + FLAG + "\n")
        return f"Close {app.name} completely and open it again."

    def autostart(self):
        return UNIT.exists() or DESKTOP.exists()

    def set_autostart(self, on):
        if not on:
            if UNIT.exists():
                run("systemctl", "--user", "disable", UNIT.name)
            UNIT.unlink(missing_ok=True)
            DESKTOP.unlink(missing_ok=True)
            return
        active = shutil.which("systemctl") and run("systemctl", "--user", "is-active", "graphical-session.target").returncode == 0
        path = UNIT if active else DESKTOP
        path.parent.mkdir(parents=True, exist_ok=True)
        if active:
            path.write_text(
                "[Unit]\nDescription=namekeeper\nPartOf=graphical-session.target\nAfter=graphical-session.target\n\n"
                f'[Service]\nWorkingDirectory={ROOT}\nExecStart="{sys.executable}" -m companion\nRestart=on-failure\nRestartSec=3\n\n'
                "[Install]\nWantedBy=graphical-session.target\n"
            )
            run("systemctl", "--user", "daemon-reload")
            run("systemctl", "--user", "enable", UNIT.name)
        else:
            path.write_text(f'[Desktop Entry]\nType=Application\nName=namekeeper\nPath={ROOT}\nExec="{sys.executable}" -m companion\n')
