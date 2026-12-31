"""
app.py
Entry point for the desktop app. Run this with:

    python app.py

This opens one native window (no browser tab, no server URL to visit) with
the frontend/index.html page rendered inside it, and wires up the Api
bridge from api.py so JavaScript in that page can call real Python code.
"""

import logging
import os
import sys
import threading
import time


def _quiet_console():
    """Started without a console window (Run Chimera.vbs, pythonw, a notification click): Python has nowhere to
    print, so its output and any crash go to ~/Chimera/logs/console.log instead (kept under 2 MB)."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = os.path.join(os.path.expanduser("~"), "Chimera", "logs")
    try:
        os.makedirs(log_dir, exist_ok=True)
        path = os.path.join(log_dir, "console.log")
        if os.path.exists(path) and os.path.getsize(path) > 2 * 1024 * 1024:
            os.replace(path, path + ".old")
        f = open(path, "a", encoding="utf-8", buffering=1, errors="replace")
        f.write(f"\n===== Chimera started {__import__('datetime').datetime.now():%Y-%m-%d %H:%M:%S} "
                f"({' '.join(sys.argv[1:]) or 'window'}) =====\n")
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f
    except OSError:
        pass


def _write_crash(exc_text):
    """Run Chimera.vbs shows this in its message box if Chimera fails to start."""
    try:
        log_dir = os.path.join(os.path.expanduser("~"), "Chimera", "logs")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, "last_crash.txt"), "w", encoding="utf-8") as f:
            f.write(exc_text)
    except OSError:
        pass


_quiet_console()
try:
    import webview

    from api import Api
except Exception:                       # a missing package / broken file: say why, even with no window
    import traceback as _tb
    _write_crash(_tb.format_exc())
    raise


class _DisposedFilter(logging.Filter):
    """Drops pywebview's 'Error occurred in script … Cannot access a disposed object' (window already closed)."""
    def filter(self, record):
        exc = record.exc_info[1] if record.exc_info else None
        text = f"{record.getMessage()} {exc or ''} {type(exc).__name__ if exc else ''}"
        return not ("disposed object" in text.lower() or "ObjectDisposedException" in text)

APP_TITLE = "C H I M E R A"
APP_ICON = "frontend/assets/chimera.ico"


# In a normal dev run, frontend/ sits one folder up from this file. Inside
# a PyInstaller-built exe, bundled data (added via build.py's --add-data)
# is extracted to a temp folder at sys._MEIPASS instead — so the frontend
# path has to be resolved differently depending on which situation we're
# actually running in.
if getattr(sys, "frozen", False):
    FRONTEND_DIR = os.path.join(sys._MEIPASS, "frontend")
else:
    FRONTEND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "frontend")

# Windows touchpads give Edge/WebView2 an "elastic" bounce: scrolling past the
# top drags the whole page down and shows an empty gap. Chimera is an app, not
# a web page, so switch that off (frontend/css/theme.css also blocks it).
_wv_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
if "ElasticOverscroll" not in _wv_args:
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (_wv_args + " --disable-features=ElasticOverscroll").strip()

# The splash soundtrack (Settings › Customize Appearance) plays as Chimera opens, before any click — let it.
_wv_args = os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "")
if "autoplay-policy" not in _wv_args:
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (_wv_args + " --autoplay-policy=no-user-gesture-required").strip()

INDEX_HTML = os.path.join(FRONTEND_DIR, "index.html")
ICON_PATH = os.path.join(FRONTEND_DIR, "assets", "chimera.ico")


def api_public_non_methods(obj):
    """Public attributes that aren't methods. Must be empty, or pywebview can't expose the API."""
    import inspect
    out = []
    for name in dir(obj):
        if name.startswith("_"):
            continue
        attr = getattr(obj, name)
        if not (inspect.ismethod(attr) or inspect.isfunction(attr)):
            out.append(name)
    return out


TITLE_BAR_RGB = (0x1C, 0x1C, 0x1E)   # same charcoal as the sidebar (theme --color-sidebar-bg)


def style_title_bar(window, rgb=TITLE_BAR_RGB):
    """
    Colours the native Windows title bar to match the app.
    Windows 11: exact caption colour + white title text (DWM attributes 35/36).
    Windows 10 (2004+): no custom colours, but the dark title bar (attribute 20,
    or 19 on older builds) is close to the sidebar colour.
    Anything else (or any failure) leaves the normal title bar — never crashes.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        hwnd = None
        try:
            hwnd = int(window.native.Handle.ToInt64())
        except Exception:
            hwnd = ctypes.windll.user32.FindWindowW(None, APP_TITLE)
        if not hwnd:
            logging.info("Title bar: window handle not found")
            return False
        dwm = ctypes.windll.dwmapi

        def set_attr(attr, value):
            v = ctypes.c_int(value)
            return dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), ctypes.c_uint(attr), ctypes.byref(v), ctypes.sizeof(v))

        if set_attr(20, 1) != 0:          # dark title bar (Windows 10 2004+ / 11)
            set_attr(19, 1)               # same, older Windows 10 builds
        r, g, b = rgb
        caption = set_attr(35, r | (g << 8) | (b << 16))   # COLORREF is 0x00BBGGRR (Windows 11)
        set_attr(36, 0x00FFFFFF)                            # title text: white
        set_attr(34, r | (g << 8) | (b << 16))              # window border
        logging.info("Title bar styled (caption colour %s)", "applied" if caption == 0 else "not supported, dark mode only")
        return True
    except Exception as e:
        logging.info("Title bar styling skipped: %s", e)
        return False


APP_ID = "Binusha.Chimera.SFA"   # Windows taskbar identity (so it isn't grouped as "Python")


def bring_to_front():
    """If Chimera's window is already open, restores it and brings it to the front. Returns True if it was."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, APP_TITLE)
        if not hwnd:
            return False
        come_to_front(None, tries=2)            # restored, on top of the other apps, with the keyboard
        return True
    except Exception:
        return False


def _own_hwnd(window=None):
    """Chimera's window handle: from pywebview (WinForms), else by its title."""
    import ctypes
    try:
        h = window.native.Handle.ToInt64() if window is not None and getattr(window, "native", None) is not None else 0
        if h:
            return h
    except Exception:
        pass
    return ctypes.windll.user32.FindWindowW(None, APP_TITLE) or 0


def come_to_front(window=None, tries=4):
    """When Chimera opens (or restarts after Update Chimera.bat), put its window in front of every other app, like any
    program you start. Windows only lets the app the user is using take the front, and Chimera's window appears a few
    seconds after the click (Python is starting) — so it's lifted on top for a moment (TOPMOST, then back to normal,
    which leaves it in front without staying 'always on top'), and given the keyboard with the same trick Windows'
    own launcher uses (joining the input of the app in front, and a tap of Alt)."""
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    HWND_TOPMOST, HWND_NOTOPMOST = wintypes.HWND(-1), wintypes.HWND(-2)
    FLAGS = 0x0001 | 0x0002 | 0x0040                       # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
    for i in range(tries):
        try:
            hwnd = _own_hwnd(window)
            if hwnd:
                if user32.IsIconic(hwnd):
                    user32.ShowWindow(hwnd, 9)               # SW_RESTORE
                user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, FLAGS)
                user32.SetWindowPos(hwnd, HWND_NOTOPMOST, 0, 0, 0, 0, FLAGS)
                fg = user32.GetForegroundWindow()
                mine, theirs = kernel32.GetCurrentThreadId(), user32.GetWindowThreadProcessId(fg, None)
                joined = bool(theirs and theirs != mine and user32.AttachThreadInput(theirs, mine, True))
                user32.keybd_event(0x12, 0, 0, 0)            # a tap of Alt: Windows then lets this app take the front
                user32.keybd_event(0x12, 0, 2, 0)
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                user32.SetActiveWindow(hwnd)
                if joined:
                    user32.AttachThreadInput(theirs, mine, False)
                if user32.GetForegroundWindow() == hwnd:
                    return True
        except Exception as e:
            logging.info("Bringing Chimera to the front: %s", e)
        time.sleep(0.4 + 0.3 * i)
    return False


def set_app_identity():
    """Before any window exists: tell Windows this is Chimera, not python.exe, so the
    taskbar uses Chimera's own icon and groups its windows separately."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception as e:
        logging.info("App identity not set: %s", e)


def center_window(window, fit=0.94):
    """Before the window first appears: put it in the middle of the screen it opens on, and never make it bigger
    than that screen's free area (the part above the taskbar). Runs on the window's own thread (before_show)."""
    if os.name != "nt":
        return
    try:
        from System.Windows.Forms import Screen, FormStartPosition
        from System.Drawing import Point, Size
        form = window.native
        area = Screen.FromHandle(form.Handle).WorkingArea          # physical pixels, taskbar left out
        w, h = min(form.Width, int(area.Width * fit)), min(form.Height, int(area.Height * fit))
        form.StartPosition = FormStartPosition.Manual
        form.Size = Size(w, h)
        form.Location = Point(area.X + (area.Width - w) // 2, area.Y + (area.Height - h) // 2)
    except Exception as e:
        logging.info("Window not centred before showing: %s", e)


def center_window_now(window, fit=0.94):
    """Once the window is showing: if it isn't in the middle of its screen (or doesn't fit), move it there.
    Plain Windows calls, so it also works on pywebview versions without before_show."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        try:
            hwnd = int(window.native.Handle.ToInt64())
        except Exception:
            hwnd = user32.FindWindowW(None, APP_TITLE)
        if not hwnd or user32.IsZoomed(hwnd) or user32.IsIconic(hwnd):
            return

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        mon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)          # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO(); mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return
        wa, r = mi.rcWork, wintypes.RECT()
        user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
        aw, ah = wa.right - wa.left, wa.bottom - wa.top
        w, h = min(r.right - r.left, int(aw * fit)), min(r.bottom - r.top, int(ah * fit))
        x, y = wa.left + (aw - w) // 2, wa.top + (ah - h) // 2
        if abs(r.left - x) <= 4 and abs(r.top - y) <= 4 and (r.right - r.left) == w and (r.bottom - r.top) == h:
            return                                                   # already centred
        SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
        user32.SetWindowPos(wintypes.HWND(hwnd), None, x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE)
    except Exception as e:
        logging.info("Window not centred: %s", e)


def set_window_icon(window, icon_path=None):
    """Puts Chimera's icon on the window (title bar, taskbar, Alt+Tab) instead of Python's."""
    icon_path = icon_path or ICON_PATH
    if os.name != "nt" or not os.path.exists(icon_path):
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int,
                                      ctypes.c_int, wintypes.UINT]
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        hwnd = None
        try:
            hwnd = int(window.native.Handle.ToInt64())
        except Exception:
            hwnd = user32.FindWindowW(None, APP_TITLE)
        if not hwnd:
            return False
        IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x0010, 0x0080
        big = user32.LoadImageW(None, os.path.abspath(icon_path), IMAGE_ICON, 256, 256, LR_LOADFROMFILE)
        small = user32.LoadImageW(None, os.path.abspath(icon_path), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if big:
            user32.SendMessageW(hwnd, WM_SETICON, 1, big)      # ICON_BIG: taskbar, Alt+Tab
        if small:
            user32.SendMessageW(hwnd, WM_SETICON, 0, small)    # ICON_SMALL: title bar
        try:                                                   # the WinForms window itself, too
            from System.Drawing import Icon
            window.native.Icon = Icon(os.path.abspath(icon_path))
        except Exception:
            pass
        logging.info("Window icon set")
        return True
    except Exception as e:
        logging.info("Window icon not set: %s", e)
        return False


def main():
    _quiet_console()
    try:
        _main()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        text = traceback.format_exc()
        _write_crash(text)
        try:
            logging.error("Chimera stopped with an error:\n%s", text)
            print(text, file=sys.stderr)
        except Exception:
            pass
        sys.exit(1)


def _main():
    # Windows Task Scheduler launches "Chimera.exe --scheduled": run the due
    # SFA automation headless and exit, without opening a window.
    # The always-on desktop icon helper (Settings › Customize Appearance › Desktop icon: "Always").
    if "--icon-helper" in sys.argv:
        import desktop_icon
        sys.exit(desktop_icon.helper_main())

    if "--scheduled" in sys.argv or "--run-now" in sys.argv:
        import run_scheduled
        sys.exit(run_scheduled.main(["--now"] if "--run-now" in sys.argv else []))

    # A Chimera notification was clicked ("--open chimera:open?action=…"): open that screen. If Chimera is
    # already open, bring its window to the front and leave the request for it; otherwise start normally.
    if "--open" in sys.argv:
        import desktop_notify
        i = sys.argv.index("--open")
        desktop_notify.request_open(sys.argv[i + 1] if i + 1 < len(sys.argv) else "")
        if bring_to_front():
            sys.exit(0)

    # Keep a log so problems (including pywebview's own errors) leave a trace.
    log_dir = os.path.join(os.path.expanduser("~"), "Chimera", "logs")
    os.makedirs(log_dir, exist_ok=True)
    logging.basicConfig(filename=os.path.join(log_dir, "chimera.log"), level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.info("Chimera starting")

    # Started by "Update Chimera.bat" (the old window restarting with an update): wait for it to close first
    import self_update
    resume_view = self_update.after_start(sys.argv)

    set_app_identity()          # must happen before the window exists
    try:                        # name + logo for Windows notifications, and the chimera: link they open
        import desktop_notify
        import threading
        threading.Thread(target=desktop_notify.setup, daemon=True).start()
    except Exception as e:
        logging.info("Notifications not set up: %s", e)
    api = Api()
    bad = api_public_non_methods(api)
    if bad:  # would break pywebview's API discovery — see Api.__init__
        logging.error("Api has public non-method attributes: %s", bad)

    window_kwargs = dict(
        js_api=api,
        width=1280,
        height=800,
        min_size=(1000, 650),
    )

    # Best-effort in-window title-bar icon — supported on some pywebview
    # versions/backends, not others. This is NOT what controls the
    # Windows taskbar/Explorer icon once packaged — that comes from the
    # --icon flag baked into the .exe at build time (see build.py). If
    # this argument isn't supported by your installed pywebview version,
    # it's simply ignored rather than crashing the app.
    try:
        window = webview.create_window(APP_TITLE, INDEX_HTML, icon=ICON_PATH, **window_kwargs)
    except TypeError:
        window = webview.create_window(APP_TITLE, INDEX_HTML, **window_kwargs)

    # File-picker dialogs (used by the Import Data screen) need a real
    # window reference — the Api object doesn't have one until the
    # window actually exists, so it's attached here rather than in
    # Api.__init__.
    api._win = window

    # Update Chimera.bat: restart with the new files when asked (after the current runs), on the same screen
    self_update.watch(api, window)
    if resume_view:
        try:
            import desktop_notify
            desktop_notify.request_open(f"chimera:open?action={resume_view}")
        except Exception:
            pass

    # Scheduled SFA runs while the window is open (Task Scheduler covers when it's closed).
    import scheduler
    api._scheduler = scheduler.InAppScheduler()
    api._scheduler.start()

    # The desktop shortcut glitches now and then (Settings › Customize Appearance › Desktop icon)
    try:
        import desktop_icon
        desktop_icon.start_in_app()
    except Exception as e:
        logging.info("Desktop icon glitch not started: %s", e)

    # Open in the middle of the screen (and never taller than the space above the taskbar)
    if hasattr(window.events, "before_show"):
        window.events.before_show += lambda: center_window(window)
    window.events.shown += lambda: (center_window_now(window), style_title_bar(window), set_window_icon(window))
    # ...and in front of whatever else is open, like any app you start
    window.events.shown += lambda: threading.Thread(target=come_to_front, args=(window,), daemon=True).start()
    # Closing the window stops Chimera's own runs and frees the run lock, so the
    # next run doesn't report "Another SFA run is already in progress".
    window.events.closing += lambda: api._on_window_closing()
    window.events.closing += lambda: __import__("desktop_icon").stop_in_app()

    # While the window closes, an answer the screen was still waiting for (a live-progress poll, the splash, the
    # Overview boxes) can arrive after the window is gone. pywebview then prints a long "Cannot access a
    # disposed object" traceback in the black window. It's harmless — hide just that one.
    logging.getLogger("pywebview").addFilter(_DisposedFilter())

    webview.start()


if __name__ == "__main__":
    main()
