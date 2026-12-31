"""
self_update.py — "Update Chimera.bat": after you paste an update's files, the open Chimera window restarts by
itself with the new code, on the same screen.

Python code can't be swapped inside a running program safely (runs, browsers and WhatsApp hold the old code), so
Chimera restarts: it waits until nothing is running (a report download, loadings, WhatsApp sending…), starts a new
Chimera, and closes the old window. It takes a few seconds.

  py backend\\self_update.py --request     (what the .bat runs) asks the open Chimera to restart and waits, printing
                                          what happens; if Chimera isn't open, it says so (the .bat then starts it).

Files (in %USERPROFILE%\\Chimera\\data):
  running.json         the open Chimera writes {pid, at} every 2 s, so the .bat can tell whether it's open
  update_request.json  the .bat asks for a restart
  update_status.json   what the open Chimera is doing about it (waiting for a run / restarting / closing)
  close_request.json   Chimera's setup (installer/setup_engine.py) asks it to CLOSE for an update — the same wait for
                       runs, but no restart: the setup installs, then starts the new Chimera itself.
                       {"force": true} = the user pressed "Stop the runs and close now" in the setup.
"""
import json
import logging
import os
import subprocess
import sys
import threading
import time

DATA_DIR = os.path.join(os.path.expanduser("~"), "Chimera", "data")
RUNNING = os.path.join(DATA_DIR, "running.json")
REQUEST = os.path.join(DATA_DIR, "update_request.json")
STATUS = os.path.join(DATA_DIR, "update_status.json")
CLOSE_REQUEST = os.path.join(DATA_DIR, "close_request.json")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "backend", "app.py")
BEAT_S = 2
POLL_S = 1                         # how often the .bat looks at what the open Chimera is doing
WAIT_FOR_RUNS_S = 60 * 60          # a run still going after an hour: restart anyway (it's stopped cleanly)


def _write(path, obj):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    except OSError:
        pass


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            k32.GetExitCodeProcess(h, ctypes.byref(code))
            return code.value == 259                       # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def open_chimera():
    """{pid, at} of the open Chimera window, or None."""
    r = _read(RUNNING)
    if r and time.time() - r.get("at", 0) < BEAT_S * 4 and pid_alive(r.get("pid")):
        return r
    return None


# ---------------------------------------------------------------------------
# Inside the open Chimera
# ---------------------------------------------------------------------------
def _busy():
    """What's running in this Chimera right now (plain words), [] if nothing."""
    out = []
    try:
        import running_now
        out = [p.get("label") or p.get("kind") or "a run" for p in running_now.running() if p.get("active")]
    except Exception:
        pass
    try:
        import lanes
        for l in lanes.active_lanes():
            w = lanes.LABELS.get(l, l)
            if not any(w.split(" ", 1)[-1] in x.lower() for x in out):
                out.append(w)
    except Exception:
        pass
    try:
        import whatsapp_sender
        if whatsapp_sender.WA.snapshot().get("active") and not any("whatsapp" in x.lower() for x in out):
            out.append("WhatsApp sending")
    except Exception:
        pass
    return out


def _js(window, code):
    try:
        return window.evaluate_js(code)
    except Exception:
        return None


def _notice(window, text):
    """A note at the top of Chimera's window (replaces the last one; '' removes it)."""
    _js(window, "(() => { let b = document.getElementById('chimera-update-note'); if (!b) { b = document.createElement('div');"
                " b.id = 'chimera-update-note'; b.style.cssText = 'position:fixed;top:10px;left:50%;transform:translateX(-50%);"
                "z-index:99999;background:#1f2937;color:#fff;padding:10px 16px;border-radius:10px;font:14px Segoe UI,sans-serif;"
                "box-shadow:0 6px 24px rgba(0,0,0,.3);max-width:70%;'; document.body.appendChild(b); }"
                f" b.textContent = {json.dumps(text)}; b.style.display = {json.dumps('block' if text else 'none')}; }})()")


def _command(view):
    """How to start the new Chimera: the same windowless Python (never a black window), the same app."""
    if getattr(sys, "frozen", False):
        cmd = [sys.executable]
    else:
        exe = sys.executable
        if sys.platform == "win32":
            w = os.path.join(os.path.dirname(exe), "pythonw.exe")
            if os.path.exists(w):
                exe = w
        cmd = [exe, APP]
    return cmd + ["--after-pid", str(os.getpid())] + (["--view", view] if view else [])


def _restart(api, window):
    view = _js(window, "(() => { const v = [...document.querySelectorAll('.view')].find(e => e.style.display === 'block');"
                       " return v ? v.id.replace(/^view-/, '') : ''; })()") or ""
    _write(STATUS, {"state": "restarting", "at": time.time(), "pid": os.getpid()})
    _notice(window, "Update ready — Chimera is restarting with the new files…")
    logging.info("Update: restarting (view %s)", view)
    flags = 0
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200                    # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(_command(view), cwd=ROOT, creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        _write(STATUS, {"state": "failed", "at": time.time(), "message": f"Couldn't start the new Chimera: {e}"})
        _notice(window, f"Couldn't restart Chimera ({e}) — close it and open it again.")
        return
    try:
        api._on_window_closing()                           # stops its runs cleanly and frees the run lock
    except Exception:
        pass
    _remove(RUNNING)
    try:
        window.destroy()
    except Exception:
        os._exit(0)


def _close_for_setup(api, window, version):
    _write(STATUS, {"state": "closing", "for": "close", "at": time.time(), "pid": os.getpid()})
    _notice(window, f"Chimera {version} is being installed — Chimera closes now and opens again when it's done."
            if version else "Chimera is being updated — it closes now and opens again when it's done.")
    logging.info("Setup: closing for the update to %s", version or "a new version")
    time.sleep(1.2)                                        # long enough to read the note
    try:
        api._on_window_closing()                           # stops its runs cleanly and frees the run lock
    except Exception:
        pass
    _remove(RUNNING)
    try:
        window.destroy()
    except Exception:
        os._exit(0)


def watch(api, window):
    """Started by app.py: the heartbeat, and the restart when Update Chimera.bat asks for one."""
    started = time.time()

    def loop():
        waiting_since = None
        while True:
            _write(RUNNING, {"pid": os.getpid(), "at": time.time(), "root": ROOT})
            close = _read(CLOSE_REQUEST)
            if close and close.get("at", 0) > started - 5:
                busy = [] if close.get("force") else _busy()
                if busy:
                    _write(STATUS, {"state": "waiting", "for": "close", "at": time.time(), "busy": busy})
                    _notice(window, f"Chimera {close.get('to', '')} is ready to install — Chimera closes for it when "
                                    "this finishes: " + ", ".join(busy) + ".")
                else:
                    _remove(CLOSE_REQUEST)
                    _close_for_setup(api, window, close.get("to", ""))
                    return
                time.sleep(BEAT_S)
                continue
            elif close:
                _remove(CLOSE_REQUEST)
            req = _read(REQUEST)
            if req and req.get("at", 0) > started - 5:
                busy = _busy()
                if busy and (waiting_since is None or time.time() - waiting_since < WAIT_FOR_RUNS_S):
                    waiting_since = waiting_since or time.time()
                    _write(STATUS, {"state": "waiting", "at": time.time(), "busy": busy})
                    _notice(window, "Update ready — Chimera restarts when this finishes: " + ", ".join(busy) + ".")
                else:
                    _remove(REQUEST)
                    _restart(api, window)
                    return
            elif req:                                       # an old request from before this Chimera started
                _remove(REQUEST)
            time.sleep(BEAT_S)

    threading.Thread(target=loop, daemon=True, name="chimera-update-watch").start()


def after_start(argv):
    """In the new Chimera: wait for the old one to close (so two windows never run together); -> the view to open."""
    if "--after-pid" in argv:
        i = argv.index("--after-pid")
        pid = argv[i + 1] if i + 1 < len(argv) else ""
        t0 = time.time()
        while pid_alive(pid) and time.time() - t0 < 30:
            time.sleep(0.3)
    _write(STATUS, {"state": "done", "at": time.time(), "pid": os.getpid()})
    if "--view" in argv:
        i = argv.index("--view")
        return argv[i + 1] if i + 1 < len(argv) else ""
    return ""


# ---------------------------------------------------------------------------
# Update Chimera.bat
# ---------------------------------------------------------------------------
APP_TITLE = "C H I M E R A"          # app.py's window title


def window_open():
    """Is a Chimera window open (any version)? Windows only; False elsewhere."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.user32.FindWindowW(None, APP_TITLE))
    except Exception:
        return False


def request_restart(timeout_s=WAIT_FOR_RUNS_S + 300, out=print):
    """-> 0 restarted, 2 Chimera isn't open (the .bat starts it), 3 an older Chimera is open that can't restart
    itself (close it by hand once), 1 it didn't restart."""
    cur = open_chimera()
    if not cur:
        if window_open():
            out("Chimera is open, but it's from before this update, so it can't restart itself yet.")
            return 3
        out("Chimera isn't open — starting it with the new files.")
        return 2
    _remove(STATUS)
    _write(REQUEST, {"at": time.time()})
    out("Asked the open Chimera to restart with the new files…")
    t0, last = time.time(), ""
    while time.time() - t0 < timeout_s:
        st = _read(STATUS) or {}
        if st.get("state") == "waiting":
            msg = "Waiting for this to finish first: " + ", ".join(st.get("busy") or []) + " (Chimera restarts by itself)."
            if msg != last:
                out(msg)
                last = msg
        elif st.get("state") == "failed":
            out(st.get("message") or "Chimera couldn't restart — close it and open it again.")
            return 1
        elif st.get("state") == "done" and st.get("pid") != cur["pid"]:
            out("Done — Chimera restarted with the new update.")
            return 0
        elif st.get("state") == "restarting":
            if time.time() - st.get("at", time.time()) > 60 and not pid_alive(cur["pid"]) and not open_chimera():
                out("The old Chimera closed but the new one didn't start — starting it now.")
                return 2
        elif not pid_alive(cur["pid"]):                     # closed by hand meanwhile
            out("Chimera was closed — starting it with the new files.")
            return 2
        time.sleep(POLL_S)
    out("Chimera didn't restart in time — close it and open it again.")
    return 1


if __name__ == "__main__":
    if "--request" in sys.argv:
        sys.exit(request_restart())
    if "--is-open-window" in sys.argv:                 # any Chimera window, old versions too
        sys.exit(0 if (open_chimera() or window_open()) else 1)
    if "--is-open" in sys.argv:
        sys.exit(0 if open_chimera() else 1)
    print(__doc__)
