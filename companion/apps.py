import re
from dataclasses import dataclass


@dataclass(frozen=True)
class App:
    name: str
    linux: tuple = ()
    windows: tuple = ()
    mac: tuple = ()
    linux_flags: str = ""
    skip: str = ""

    def skips(self, url):
        return bool(self.skip and url and re.search(self.skip, url))


APPS = (
    App(
        "ChatGPT",
        linux=("ChatGPT",),
        windows=("ChatGPT.exe",),
        mac=("com.openai.chat", "com.openai.codex"),
        linux_flags="chatgpt-flags.conf",
        skip=r"^https://(auth|auth0)\.openai\.com/",
    ),
    App(
        "Claude",
        linux=("claude-desktop",),
        windows=("claude.exe",),
        mac=("com.anthropic.claudefordesktop",),
        linux_flags="claude-desktop-flags.conf",
        skip=r"^https://[^/]+/(epitaxy|code|claude-code-desktop|local_sessions|login|logout|oauth|magic-link|settings)(/|$|\?)",
    ),
    App("Gemini", windows=("Gemini.exe",), mac=("com.google.gemini", "com.google.GeminiMacOS")),
    App("Copilot", windows=("Copilot.exe", "mscopilot.exe", "M365Copilot.exe"), mac=("com.microsoft.copilot-mac",)),
    App("Perplexity", windows=("Perplexity.exe",), mac=("ai.perplexity.mac",)),
)


def find(system, program):
    program = (program or "").lower()
    for app in APPS:
        if program and program in (name.lower() for name in getattr(app, system)):
            return app
    return None
