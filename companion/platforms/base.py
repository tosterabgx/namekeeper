from dataclasses import dataclass


PICK = "Choose files to anonymize"


class Unreadable(Exception):
    pass


@dataclass
class Target:
    app: object
    pid: int
    window: object = None
    rect: tuple = None


@dataclass
class Box:
    text: str
    rect: tuple = None
    handle: object = None


def same(a, b):
    return "".join(a.split()) == "".join(b.split())


def arrived(now, text):
    return "".join(now.split()).startswith("".join(text.split()))


class Platform:
    holds_files = False

    def __init__(self, clipboard):
        self.clipboard = clipboard

    def give_back(self, saved, ours):
        try:
            still = self.holds(ours)
        except Exception:
            still = True
        if still:
            self.clipboard.restore(saved)

    def holds(self, text):
        return (self.clipboard.text() or "").replace("\r\n", "\n") == text.replace("\r\n", "\n")

    def close(self):
        pass

    def front(self):
        raise NotImplementedError

    def back(self, target):
        pass

    def pressed(self):
        pass

    def read(self, target):
        raise NotImplementedError

    def replace(self, target, box, text, leave=True):
        saved = self.clipboard.snapshot()
        try:
            self.clipboard.set(text)
        except Exception:
            self.give_back(saved, text)
            raise
        try:
            result = self.paste(target, box, text)
        except Exception:
            result = "manual"
        if result != "manual" or not leave:
            self.give_back(saved, text)
        return result

    def raise_dialog(self):
        pass

    def watch_pickers(self, wanted, opened):
        pass

    def attachments(self, target, box):
        return []

    def detach(self, target, box, name):
        return False

    def attach(self, target, box, paths):
        self.clipboard.set_files(paths)
        try:
            return bool(target and box) and self.paste_files(target, box)
        except Exception:
            return False

    def paste_files(self, target, box):
        return False

    def paste(self, target, box, text):
        raise NotImplementedError

    def conversation(self, target):
        return []

    def can_enable(self, app):
        return False

    def enable(self, app):
        return ""

    def autostart(self):
        return False

    def set_autostart(self, on):
        pass
