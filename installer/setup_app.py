"""
setup_app.py — the Chimera setup window (Chimera_Setup_<version>.exe). The work itself is in setup_engine.py.

Built into one .exe by installer/build_setup.py (run "Build Chimera Setup.bat"); the .exe carries:
    payload/      app.zip (Chimera's files), version.json, whats_new.txt, python-embed.zip, get-pip.py, wheels/,
                  uninstall.ps1
    setup_ui/     index.html (the window) + intro.mp4 + logo pictures

Try the window on your own PC without installing anything:  py installer\\setup_app.py --demo
"""
import os
import sys
import threading
import time

HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import setup_engine as E  # noqa: E402

UI = os.path.join(HERE, "setup_ui", "index.html")
TITLE = "Chimera Setup"                       # never "C H I M E R A": the engine finds the open Chimera by that title


class DemoSetup(E.Setup):
    """--demo: walks through the steps with made-up timings and touches nothing."""

    def step_check(self):
        self._fake(["Looking at Windows, the browser, the internet and free space…", "This PC is ready"], 1.2)

    def step_close(self):
        self._fake(["Asking Chimera to close when its runs finish…", "Chimera is closed"], 1.4)

    def step_backup(self):
        self._fake(["Copying your databases and settings…", "38 files backed up"], 1.4)

    def step_python(self):
        self.step_text("Python 3.14 is ready")
        return True

    def step_packages(self):
        names = [("pandas 2.3.3", "11.4 MB"), ("playwright 1.57.0", "35.1 MB"), ("reportlab 4.4.4", "1.9 MB"),
                 ("pywebview 6.1", "480 kB"), ("winrt-Windows.Media.Ocr 3.2.1", "120 kB")]
        for i, (n, size) in enumerate(names):
            for k in range(20):
                self.check_cancel()
                self.frac((i + k / 20) / len(names) * .9)
                self.step_text(f"Downloading {n} · {size} · {k * 5}%")
                time.sleep(.07)
        self._fake(["Installing 5 packages…", "5 packages installed"], 1.2)

    def step_files(self):
        self._fake(["Unpacking Chimera's files…", f"Chimera {self.payload.version}'s files are in place"], 1.2)

    def step_upgrade(self):
        self._fake(["Upgrading your databases with the new version…", "Your data works with the new version"], 1.2)

    def step_finish(self):
        self._fake(["Making the shortcuts…", "Pointing Windows' scheduled runs at the new Chimera…", "All done"], 1.4)

    def _fake(self, texts, secs):
        for i, t in enumerate(texts):
            self.step_text(t)
            for k in range(10):
                self.check_cancel()
                self.frac((i + k / 10) / len(texts))
                time.sleep(secs / len(texts) / 10)

    def online(self):
        return True

    def rollback(self):
        return ["nothing — this was a demo"]

    def launch(self):
        pass


class Api:
    def __init__(self, demo=False):
        self._demo = demo
        self._window = None
        self._paths = E.Paths()
        self._payload = E.Payload(os.path.join(HERE, "payload"))
        self._setup = None

    def info(self):
        p = E.plan(self._paths, self._payload)
        if self._demo:
            p.update(mode=os.environ.get("CHIMERA_DEMO_MODE", "update"), **{"from": "1.0.3"})
            p["to"] = self._payload.version if self._payload.version != "0.0.0" else "1.0.4"
            p["whats_new"] = p["whats_new"] or ["Cancelled invoices register and report", "Burning-logo setup with updates that keep your data"]
        p["demo"] = self._demo
        return p

    def start(self, options):
        if self._setup and self._setup.result is None and self._setup.thread and self._setup.thread.is_alive():
            return {"ok": False, "message": "Already running"}
        cls = DemoSetup if self._demo else E.Setup
        self._setup = cls(self._paths, self._payload, options or {})
        if self._demo:
            self._setup.plan = self.info()
        self._setup.start()
        return {"ok": True, "log": self._setup.log_path}

    def status(self, since=0):
        return self._setup.snapshot(int(since or 0)) if self._setup else None

    def answer(self, qid, choice):
        if self._setup:
            self._setup.answer(qid, choice)

    def cancel(self):
        if self._setup:
            self._setup.cancel()

    def running(self):
        s = self._setup
        return bool(s and s.result is None and s.thread and s.thread.is_alive())

    def open_log(self):
        if self._setup and os.name == "nt":
            os.startfile(self._setup.log_path)

    def open_backup(self):
        b = self._setup and self._setup.undo.get("backup")
        if b and os.name == "nt":
            os.startfile(b)

    def finish(self, launch=True):
        """The last screen's button: open the new Chimera (if ticked) and close the setup."""
        if self._setup and self._setup.result and self._setup.result.get("ok") and launch:
            self._setup.launch()
        self.close()

    def minimize(self):
        if self._window:
            self._window.minimize()

    def close(self):
        if self.running():
            return False
        if self._window:
            threading.Thread(target=self._window.destroy, daemon=True).start()
        return True


def only_one():
    """A second double-click on the setup just brings nothing up (one setup at a time)."""
    if os.name != "nt":
        return True
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\ChimeraSetupRunning")
    return ctypes.windll.kernel32.GetLastError() != 183            # ERROR_ALREADY_EXISTS


def message_box(text, title=TITLE):
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
    else:
        print(text)


def main():
    demo = "--demo" in sys.argv
    if not only_one():
        message_box("Chimera's setup is already open.")
        return
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
                                                           + " --autoplay-policy=no-user-gesture-required").strip()
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Binusha.Chimera.Setup")
        except Exception:
            pass
    try:
        import webview
    except ImportError:
        message_box("This setup was built without its window (pywebview). Build it again with Build Chimera Setup.bat.")
        return
    api = Api(demo)
    win = webview.create_window(TITLE, UI, js_api=api, width=980, height=620, resizable=False, frameless=True,
                                easy_drag=False, background_color="#3a0c10")
    api._window = win

    def closing():
        if api.running():                       # never close in the middle: the page asks about cancelling instead
            try:
                win.evaluate_js("window.askCancel && window.askCancel()")
            except Exception:
                pass
            return False
        return True

    win.events.closing += closing
    try:
        webview.start(http_server=True, icon=os.path.join(HERE, "setup_ui", "chimera.ico"))
    except Exception as e:
        message_box("Chimera's setup window couldn't open:\n\n" + str(e) + "\n\nIt needs Microsoft Edge WebView2 "
                    "(built into Windows 11; on Windows 10 get it free from "
                    "go.microsoft.com/fwlink/p/?LinkId=2124703), and Chimera needs it too.")


if __name__ == "__main__":
    main()
