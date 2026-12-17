"""The speech page on macOS: the same ear.html as on Windows, in its own Microsoft Edge
(or Google Chrome) app window, kept out of sight. The browser's speech recognition
hears you and its voices answer. The first time, macOS asks to let the browser use
the microphone."""
from __future__ import annotations

import atexit
import subprocess
import threading
import time
from pathlib import Path

from .hub import HOME

BROWSERS = (
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    str(Path.home() / "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
)


def find_browser() -> str | None:
    return next((b for b in BROWSERS if Path(b).is_file()), None)


class MacEar:
    def __init__(self, url: str, profile: str = "edge-ear") -> None:
        self.url, self.profile = url, profile
        self.proc: subprocess.Popen | None = None

    def start(self) -> bool:
        exe = find_browser()
        if not exe:
            return False
        prof = HOME / self.profile
        prof.mkdir(parents=True, exist_ok=True)
        args = [exe, f"--app={self.url}", f"--user-data-dir={prof}", "--window-size=360,240",
                "--window-position=-12000,-12000", "--no-first-run", "--no-default-browser-check",
                "--disable-features=Translate", "--disable-sync", "--hide-crash-restore-bubble",
                "--autoplay-policy=no-user-gesture-required",
                # a page nobody looks at: keep it running at full speed
                "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                "--disable-backgrounding-occluded-windows",
                # this profile only ever opens our own loopback page: no permission bubble for the mic
                "--use-fake-ui-for-media-stream"]
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        atexit.register(self.close)
        threading.Thread(target=self._hide, daemon=True, name="updraft-ear-hide").start()
        return True

    def _hide(self) -> None:
        """macOS may pull the window back onto the screen: hide the browser app instead."""
        import AppKit

        for _ in range(60):
            time.sleep(0.25)
            if not self.proc or self.proc.poll() is not None:
                return
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(self.proc.pid)
            if app is not None and app.isFinishedLaunching():
                time.sleep(1.0)
                app.hide()
                return

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass
