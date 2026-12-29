import sys


def create(clipboard):
    if sys.platform == "win32":
        from companion.platforms.windows import Windows as System
    elif sys.platform == "darwin":
        from companion.platforms.mac import Mac as System
    else:
        from companion.platforms.linux import Linux as System
    return System(clipboard)
