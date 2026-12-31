"""
setup_engine.py — everything Chimera's setup does, without the window (setup_app.py is the window).

Where things go on the PC (nothing needs admin):
    %LOCALAPPDATA%\\Programs\\Chimera\\        the program — replaced on every update
        app\\          backend\\ + frontend\\ + requirements.txt
        python\\       Chimera's own Python (the "embeddable" one from python.org) + its packages
        install.json  which version is installed
        uninstall.ps1 Settings › Apps › Chimera › Uninstall runs this
    %USERPROFILE%\\Chimera\\                   YOUR data — never replaced, never deleted by an update:
        data\\ (chimera.db and the other stores), config\\ (SFA login, API keys), whatsapp_profile\\,
        reports\\, exports\\, downloads\\, logs\\, backups\\ (made by the setup before each update)

An update, step by step (any failure puts everything back the way it was):
    check     Windows 64-bit, Chrome/Edge, internet to pypi.org, free disk space
    close     asks the open Chimera to close when its runs finish (backend/self_update.py), waits for scheduled
              runs, and switches off Chimera's Windows scheduled tasks until the update is done
    backup    copies data\\ (databases, settings files) and config\\ to backups\\before_<version>_<time>\\
    python    sets up Chimera's own Python (only when it's missing or a different version)
    packages  downloads only the packages that are new or changed (pip's dry run says which)
    files     puts the new app\\ in place (the old one is kept as app.old until the end)
    upgrade   runs the new code's database upgrades on your real data (backend/upgrade_check.py)
    finish    shortcuts, Settings › Apps entry, Windows scheduled tasks pointed at the new Chimera
"""
import glob
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime

WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if WIN else 0
INNO_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{6B3C1A2E-5F2D-4C7B-9E0A-C41E5A1D2B7F}_is1"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Chimera"
APP_ID = "Binusha.Chimera.SFA"                # = backend/app.py's APP_ID (taskbar identity)
KEEP_BACKUPS = 3
BACKUP_EXT = {".db", ".sqlite", ".sqlite3", ".json", ".txt", ".csv", ".ini", ".cfg", ".yaml", ".yml"}
BACKUP_MAX_FILE = 500 * 1024 * 1024
NEED_FREE = 1_500_000_000                     # Python + packages (pandas, playwright…) + room to swap

STEPS = [  # id, label, weight in the bar
    ("check", "Checking this PC", 3),
    ("close", "Closing Chimera", 4),
    ("backup", "Backing up your data", 5),
    ("python", "Setting up Python", 10),
    ("packages", "Downloading packages", 58),
    ("files", "Installing Chimera's files", 8),
    ("upgrade", "Upgrading your databases", 6),
    ("finish", "Shortcuts and schedules", 6),
]


class Cancelled(Exception):
    pass


class StepFailed(Exception):
    def __init__(self, message, detail=""):
        super().__init__(message)
        self.detail = detail


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def parse_version(v):
    nums = [int(x) for x in re.findall(r"\d+", str(v or ""))][:4]
    return tuple(nums + [0] * (4 - len(nums)))


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)


def rmtree(path, tries=10):
    """Delete a folder; Windows can hold a file for a moment after a program closes, so try again."""
    for i in range(tries):
        if not os.path.exists(path):
            return True
        try:
            shutil.rmtree(path)
            return True
        except OSError:
            time.sleep(0.5 + i * 0.3)
    return not os.path.exists(path)


def move(src, dst, tries=12):
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except OSError as e:
            last = e
            time.sleep(0.5 + i * 0.3)
    raise StepFailed(f"Windows wouldn't let the setup move {os.path.basename(src)} — a Chimera window or "
                     f"run may still be using it.", str(last))


def run(cmd, timeout=120, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                          encoding="utf-8", errors="replace", **kw)


def powershell(script, timeout=60):
    return run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script], timeout=timeout)


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            k32.GetExitCodeProcess(h, ctypes.byref(code))
            return code.value == 259
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# where everything lives
# ---------------------------------------------------------------------------
class Paths:
    def __init__(self, install_dir=None, home=None):
        local = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".local", "share")
        self.install = install_dir or os.path.join(local, "Programs", "Chimera")
        self.home = home or os.path.join(os.path.expanduser("~"), "Chimera")
        self.app = os.path.join(self.install, "app")
        self.python = os.path.join(self.install, "python")
        self.info = os.path.join(self.install, "install.json")
        self.data = os.path.join(self.home, "data")
        self.config = os.path.join(self.home, "config")
        self.backups = os.path.join(self.home, "backups")
        self.logs = os.path.join(self.home, "logs")

    def py(self, windowless=False):
        if WIN:
            return os.path.join(self.python, "pythonw.exe" if windowless else "python.exe")
        return os.path.join(self.python, "bin", "python3")


class Payload:
    """What's packed inside the setup .exe (installer/payload/, made by installer/build_setup.py)."""

    def __init__(self, folder):
        self.dir = folder
        self.meta = read_json(os.path.join(folder, "version.json"), {}) or {}
        self.version = self.meta.get("version", "0.0.0")
        self.python_version = self.meta.get("python", "")
        self.app_zip = os.path.join(folder, "app.zip")
        self.python_zip = os.path.join(folder, "python-embed.zip")
        self.get_pip = os.path.join(folder, "get-pip.py")
        self.wheels = os.path.join(folder, "wheels")
        self.uninstaller = os.path.join(folder, "uninstall.ps1")

    def whats_new(self):
        try:
            with open(os.path.join(self.dir, "whats_new.txt"), encoding="utf-8") as f:
                lines = [l.rstrip() for l in f]
        except OSError:
            return []
        return [l.lstrip("-*• ").strip() for l in lines if l.strip() and not l.lstrip().startswith("#")]

    def requirements(self):
        with zipfile.ZipFile(self.app_zip) as z:
            return z.read("requirements.txt").decode("utf-8")


# ---------------------------------------------------------------------------
# Windows bits (each one does nothing off Windows, so the tests can run anywhere)
# ---------------------------------------------------------------------------
def reg_get(key, name, hive="HKCU"):
    if not WIN:
        return None
    import winreg
    try:
        with winreg.OpenKey(getattr(winreg, "HKEY_CURRENT_USER" if hive == "HKCU" else "HKEY_LOCAL_MACHINE"), key) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def reg_set_uninstall(values):
    if not WIN:
        return
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, v in values.items():
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD if isinstance(v, int) else winreg.REG_SZ, v)


def reg_delete(key):
    if not WIN:
        return
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except OSError:
        pass


def browser_found():
    if not WIN:
        return True
    for exe in ("chrome.exe", "msedge.exe"):
        for hive in ("HKLM", "HKCU"):
            if reg_get(r"Software\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe, "", hive):
                return True
    for p in (r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
              r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
              r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
              r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(os.path.expandvars(p)):
            return True
    return False


def chimera_tasks():
    """[(name, enabled)] of Chimera's Windows scheduled tasks (folder \\Chimera\\)."""
    if not WIN:
        return []
    try:
        r = run(["schtasks", "/Query", "/FO", "CSV", "/NH"], timeout=30)
    except Exception:
        return []
    out, seen = [], set()
    for line in r.stdout.splitlines():
        cells = [c.strip('"') for c in re.findall(r'"[^"]*"', line)]
        if cells and cells[0].startswith("\\Chimera\\") and cells[0] not in seen:
            seen.add(cells[0])
            out.append((cells[0], (cells[-1] if len(cells) > 2 else "").lower() != "disabled"))
    return out


def set_task(name, enabled):
    if WIN:
        try:
            run(["schtasks", "/Change", "/TN", name, "/ENABLE" if enabled else "/DISABLE"], timeout=30)
        except Exception:
            pass


def scheduled_runs(paths):
    """Chimera processes running WITHOUT a window right now (Task Scheduler runs): [(pid, started)]."""
    if not WIN:
        return []
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'run_scheduled\\.py|--scheduled|--run-now' }"
          " | Select-Object ProcessId, CreationDate | ConvertTo-Json -Compress")
    try:
        r = powershell(ps, timeout=40)
        rows = json.loads(r.stdout or "[]")
    except Exception:
        return []
    rows = rows if isinstance(rows, list) else [rows]
    return [(row.get("ProcessId"), str(row.get("CreationDate") or "")) for row in rows if row.get("ProcessId")]


def make_shortcut(lnk, target, args, workdir, icon):
    if not WIN:
        return
    q = lambda s: "'" + str(s).replace("'", "''") + "'"
    powershell(f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({q(lnk)}); $s.TargetPath = {q(target)};"
               f" $s.Arguments = {q(args)}; $s.WorkingDirectory = {q(workdir)}; $s.IconLocation = {q(icon)};"
               f" $s.Description = 'Chimera — SFA Management System'; $s.Save()")


def shortcut_paths():
    if not WIN:
        return None, None
    start = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs", "Chimera.lnk")
    try:
        r = powershell("[Environment]::GetFolderPath('Desktop')", timeout=20)
        desk = os.path.join(r.stdout.strip(), "Chimera.lnk")
    except Exception:
        desk = os.path.join(os.path.expanduser("~"), "Desktop", "Chimera.lnk")
    return start, desk


# ---------------------------------------------------------------------------
# what's on this PC already
# ---------------------------------------------------------------------------
def installed(paths):
    """{"kind": "setup"|"inno", "version", "python"} of the Chimera already installed, or None."""
    info = read_json(paths.info)
    if info and info.get("version"):
        return {"kind": "setup", "version": info["version"], "python": info.get("python", "")}
    if os.path.exists(os.path.join(paths.install, "Chimera.exe")):
        # the first setup (Inno Setup, one packed Chimera.exe); its versions were dates, always older than these
        return {"kind": "inno", "version": reg_get(INNO_KEY, "DisplayVersion") or "", "python": ""}
    return None


def plan(paths, payload):
    """What this setup will do here: install / update / repair / newer_installed."""
    cur = installed(paths)
    base = {"to": payload.version, "from": "", "install_dir": paths.install, "data_dir": paths.home,
            "data_exists": os.path.isdir(paths.data), "whats_new": payload.whats_new()}
    if not cur:
        return dict(base, mode="install")
    base["from"] = cur["version"] or "the earlier version"
    if cur["kind"] == "inno":
        return dict(base, mode="update", from_kind="inno")
    a, b = parse_version(cur["version"]), parse_version(payload.version)
    if a < b:
        return dict(base, mode="update", from_kind="setup")
    if a == b:
        return dict(base, mode="repair", from_kind="setup")
    return dict(base, mode="newer_installed", from_kind="setup")


WINDOW_TITLE = "C H I M E R A"          # backend/app.py's window title (the setup's own window is "Chimera Setup")


def open_chimera(paths):
    """{pid, at} of an open Chimera window, or None. Its heartbeat (data\\running.json, self_update.py) first; a
    Chimera from before the heartbeat is found by its window title instead ({"nobeat": True})."""
    r = read_json(os.path.join(paths.data, "running.json"))
    if r and time.time() - r.get("at", 0) < 8 and pid_alive(r.get("pid")):
        return r
    if WIN:
        try:
            import ctypes
            hwnd = ctypes.windll.user32.FindWindowW(None, WINDOW_TITLE)
            if hwnd:
                pid = ctypes.c_ulong()
                ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                return {"pid": pid.value, "at": time.time(), "nobeat": True}
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# backups
# ---------------------------------------------------------------------------
def make_backup(paths, label, progress=lambda f: None):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(paths.backups, f"before_{label}_{stamp}")
    todo = []
    for root_name, root in (("data", paths.data), ("config", paths.config)):
        for dirpath, dirs, files in os.walk(root):
            for fn in files:
                src = os.path.join(dirpath, fn)
                ext = os.path.splitext(fn)[1].lower()
                if root_name == "data" and ext not in BACKUP_EXT:
                    continue                                 # photos, screenshots, PDFs: not touched by updates
                if fn.endswith((".tmp", "-wal", "-shm", "-journal")):
                    continue
                try:
                    if os.path.getsize(src) > BACKUP_MAX_FILE:
                        continue
                except OSError:
                    continue
                todo.append((src, os.path.join(root_name, os.path.relpath(src, root))))
    os.makedirs(dest, exist_ok=True)
    done = []
    for i, (src, rel) in enumerate(todo):
        out = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        if src.lower().endswith((".db", ".sqlite", ".sqlite3")):
            try:                                            # a consistent copy, even of a database in WAL mode
                a = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
                b = sqlite3.connect(out)
                with b:
                    a.backup(b)
                a.close(); b.close()
            except sqlite3.Error:
                shutil.copy2(src, out)
        else:
            shutil.copy2(src, out)
        done.append(rel)
        progress((i + 1) / max(1, len(todo)))
    write_json(os.path.join(dest, "backup.json"), {"files": done, "label": label, "at": time.time()})
    prune_backups(paths, current=dest)
    return dest, len(done)


def prune_backups(paths, keep=KEEP_BACKUPS, current=None):
    """Keep the newest few (by the time in their names); never the one just made."""
    folders = [f for f in glob.glob(os.path.join(paths.backups, "before_*")) if f != current]
    folders.sort(key=lambda f: os.path.basename(f).rsplit("_", 1)[-1], reverse=True)
    for old in folders[keep - 1:]:
        rmtree(old)


def restore_backup(paths, dest):
    meta = read_json(os.path.join(dest, "backup.json"), {}) or {}
    roots = {"data": paths.data, "config": paths.config}
    n = 0
    for rel in meta.get("files", []):
        top, rest = rel.split(os.sep, 1) if os.sep in rel else rel.split("/", 1)
        out = os.path.join(roots[top], rest)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        for side in ("-wal", "-shm"):                        # stale journal next to a restored database
            try:
                os.remove(out + side)
            except OSError:
                pass
        shutil.copy2(os.path.join(dest, rel), out)
        n += 1
    return n


# ---------------------------------------------------------------------------
# Python + packages
# ---------------------------------------------------------------------------
def patch_pth(python_dir):
    """The embeddable Python ignores site-packages and the script's folder unless its ._pth file says so."""
    pths = glob.glob(os.path.join(python_dir, "python*._pth"))
    if not pths:
        return False
    p = pths[0]
    with open(p, encoding="utf-8") as f:
        lines = [l.rstrip("\r\n") for l in f]
    keep = [l for l in lines if l.strip() and not l.strip().lstrip("#").strip().startswith("import site")]
    for extra in ("Lib\\site-packages", "..\\app\\backend"):
        if extra not in keep:
            keep.append(extra)
    keep.append("import site")
    with open(p, "w", encoding="utf-8") as f:
        f.write("\n".join(keep) + "\n")
    return True


def python_version_of(paths):
    exe = paths.py()
    if not os.path.exists(exe):
        return ""
    try:
        r = run([exe, "-c", "import platform, pip; print(platform.python_version())"], timeout=60)
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def parse_report(path):
    """pip --dry-run --report: [(name, version)] that would be installed or changed."""
    rep = read_json(path, {}) or {}
    out = []
    for item in rep.get("install", []):
        md = item.get("metadata", {})
        out.append((md.get("name", "?"), md.get("version", "")))
    return out


class PipProgress:
    """Turns pip's output into (fraction 0..1, words) for the bar."""
    RX_COLLECT = re.compile(r"^\s*Collecting (\S+)")
    RX_DOWN = re.compile(r"^\s*Downloading (\S+)(?: \(([\d.,]+ [kMG]?B)\))?")
    RX_CACHED = re.compile(r"^\s*Using cached (\S+)")
    RX_RAW = re.compile(r"Progress (\d+) of (\d+)")
    RX_INSTALL = re.compile(r"^\s*Installing collected packages: (.*)")
    RX_DONE = re.compile(r"^\s*Successfully installed (.*)")

    def __init__(self, total):
        self.total = max(1, total)
        self.got = 0
        self.cur = None
        self.cur_frac = 0.0
        self.size = ""
        self.phase = "download"
        self.words = "Starting the downloads…"

    @staticmethod
    def _pretty(fname):
        base = os.path.basename(fname)
        m = re.match(r"([A-Za-z0-9_.]+?)-(\d[^-]*)", base)
        return f"{m.group(1).replace('_', '-')} {m.group(2)}" if m else base

    def feed(self, line):
        if self.RX_RAW.search(line) and self.phase == "download":
            a, b = (int(x) for x in self.RX_RAW.search(line).groups())
            self.cur_frac = a / b if b else 0
            if self.cur:
                self.words = f"Downloading {self.cur}" + (f" · {self.size}" if self.size else "") + f" · {int(self.cur_frac * 100)}%"
            return
        m = self.RX_DOWN.match(line) or self.RX_CACHED.match(line)
        if m:
            name = self._pretty(m.group(1).replace(".metadata", ""))
            if m.group(1).endswith(".metadata"):          # just its description, before the package itself
                self.words = f"Looking at {name}"
                return
            if self.cur is not None and self.cur != name:
                self.got += 1
            self.cur = name
            self.size = m.group(2) if m.re is self.RX_DOWN and m.lastindex and m.group(2) else ""
            self.cur_frac = 0 if m.re is self.RX_DOWN else 1
            self.words = (f"Downloading {self.cur}" + (f" · {self.size}" if self.size else "")) if m.re is self.RX_DOWN \
                else f"{self.cur} (already downloaded before)"
            return
        m = self.RX_INSTALL.match(line)
        if m:
            if self.cur is not None:
                self.got += 1
                self.cur = None
            self.phase = "install"
            n = len([x for x in m.group(1).split(",") if x.strip()])
            self.words = f"Installing {n} package{'s' if n != 1 else ''}…"
            return
        m = self.RX_DONE.match(line)
        if m:
            self.phase = "done"
            self.words = "Packages installed"

    def fraction(self):
        if self.phase == "done":
            return 1.0
        if self.phase == "install":
            return 0.9
        return min(0.88, (min(self.got, self.total) + self.cur_frac) / self.total * 0.88)


# ---------------------------------------------------------------------------
# the setup run
# ---------------------------------------------------------------------------
class Setup:
    def __init__(self, paths, payload, options=None, log_path=None):
        self.paths, self.payload = paths, payload
        self.opts = {"desktop": True, "launch": True}
        self.opts.update(options or {})
        self.plan = plan(paths, payload)
        self.lock = threading.Lock()
        self.steps = {sid: {"state": "pending", "text": ""} for sid, _, _ in STEPS}
        self.labels = {sid: label for sid, label, _ in STEPS}
        self.weights = {sid: w for sid, _, w in STEPS}
        self.cur_step, self.cur_frac = None, 0.0
        self.message = ""
        self.lines = []
        self.question = None
        self.answers = {}
        self.cancel_asked = False
        self.result = None                      # {"ok": True, ...} / {"ok": False, "message", "detail", "restored"}
        self.thread = None
        self.proc = None
        # what to undo if something fails
        self.undo = {"app_old": False, "python_old": False, "backup": None, "upgraded": False, "tasks": [],
                     "packages_before": None, "was_open": False, "packages_changed": False, "new_python": False}
        os.makedirs(paths.logs, exist_ok=True)
        self.log_path = log_path or os.path.join(paths.logs, f"setup_{datetime.now():%Y%m%d-%H%M%S}.log")
        self.log = logging.getLogger(f"chimera.setup.{id(self)}")
        self.log.setLevel(logging.INFO)
        self.log.propagate = False
        h = logging.FileHandler(self.log_path, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        self.log.addHandler(h)

    # ----------------------------------------------------------- reporting
    def say(self, text, detail=False):
        with self.lock:
            self.lines.append(text)
            if not detail:
                self.message = text
        self.log.info(text)

    def step_text(self, text):
        with self.lock:
            if self.cur_step:
                self.steps[self.cur_step]["text"] = text
            self.message = text
        self.log.info(text)

    def frac(self, f):
        with self.lock:
            self.cur_frac = max(0.0, min(1.0, f))

    def progress(self):
        total = sum(self.weights.values())
        done = 0.0
        for sid, _, w in STEPS:
            st = self.steps[sid]["state"]
            if st in ("done", "skipped"):
                done += w
            elif sid == self.cur_step:
                done += w * self.cur_frac
        return done / total

    def snapshot(self, since=0):
        with self.lock:
            return {"steps": [{"id": sid, "label": self.labels[sid], **self.steps[sid]} for sid, _, _ in STEPS],
                    "current": self.cur_step, "progress": round(self.progress(), 4), "message": self.message,
                    "lines": self.lines[since:], "line_count": len(self.lines), "question": self.question,
                    "result": self.result, "plan": self.plan, "log": self.log_path}

    # ----------------------------------------------------------- questions (the window shows them, the run waits)
    def ask(self, qid, title, text, buttons, wait=True, poll=None):
        """Show a question; with wait=False returns at once and the answer comes in later (see answered())."""
        with self.lock:
            self.answers.pop(qid, None)
            self.question = {"id": qid, "title": title, "text": text, "buttons": buttons}
        self.log.info("ASK %s: %s", qid, text)
        if not wait:
            return None
        while True:
            a = self.answered(qid)
            if a is not None:
                return a
            if self.cancel_asked:
                self.clear_question()
                raise Cancelled()
            if poll and poll():
                self.clear_question()
                return None
            time.sleep(0.2)

    def answered(self, qid):
        with self.lock:
            return self.answers.get(qid)

    def clear_question(self):
        with self.lock:
            self.question = None

    def answer(self, qid, choice):
        with self.lock:
            self.answers[qid] = choice
            if self.question and self.question["id"] == qid:
                self.question = None
        self.log.info("ANSWER %s: %s", qid, choice)

    def cancel(self):
        self.cancel_asked = True
        p = self.proc
        if p and p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass

    def check_cancel(self):
        if self.cancel_asked:
            raise Cancelled()

    # ----------------------------------------------------------- the run
    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        mode = self.plan["mode"]
        self.say(f"Chimera setup {self.payload.version} — {mode}"
                 + (f" from {self.plan['from']}" if self.plan.get("from") else ""), detail=True)
        try:
            if mode == "newer_installed":
                raise StepFailed(f"Chimera {self.plan['from']} is already installed — that's newer than this "
                                 f"setup ({self.payload.version}). Nothing was changed.")
            for sid, _, _ in STEPS:
                self.check_cancel()
                with self.lock:
                    self.cur_step, self.cur_frac = sid, 0.0
                    self.steps[sid]["state"] = "active"
                skipped = getattr(self, "step_" + sid)()
                with self.lock:
                    self.steps[sid]["state"] = "skipped" if skipped else "done"
                    self.cur_frac = 1.0
            with self.lock:
                self.cur_step = None
            self.result = {"ok": True, "version": self.payload.version, "mode": mode, "from": self.plan.get("from", ""),
                           "whats_new": self.payload.whats_new(), "backup": self.undo["backup"]}
            self.say(f"Chimera {self.payload.version} is installed.")
        except Cancelled:
            self._fail("You cancelled the setup.", "", cancelled=True)
        except StepFailed as e:
            self._fail(str(e), e.detail)
        except Exception as e:  # a bug in the setup itself: still put everything back
            import traceback
            self._fail(f"Something unexpected went wrong: {e}", traceback.format_exc())

    def _fail(self, message, detail, cancelled=False):
        with self.lock:
            if self.cur_step:
                self.steps[self.cur_step]["state"] = "failed" if not cancelled else "cancelled"
            self.question = None
        self.log.info("FAILED: %s\n%s", message, detail)
        restored = self.rollback()
        self.result = {"ok": False, "message": message, "detail": detail[-4000:], "restored": restored,
                       "cancelled": cancelled, "mode": self.plan["mode"], "from": self.plan.get("from", "")}

    # ----------------------------------------------------------- 1 check
    def step_check(self):
        self.step_text("Looking at Windows, the browser, the internet and free space…")
        if WIN:
            import platform
            if not platform.machine().endswith("64"):
                raise StepFailed("Chimera needs 64-bit Windows 10 or 11.")
        self.frac(.25)
        if not browser_found():
            a = self.ask("browser", "Google Chrome wasn't found",
                         "Chimera works SFA and WhatsApp Web through Google Chrome (or Microsoft Edge). Install Chrome "
                         "from google.com/chrome before you use Chimera. Carry on installing?",
                         [{"id": "go", "label": "Carry on", "primary": True}, {"id": "cancel", "label": "Cancel setup"}])
            if a == "cancel":
                raise Cancelled()
        self.frac(.5)
        while True:
            free = shutil.disk_usage(os.path.splitdrive(self.paths.install)[0] + os.sep if WIN else "/").free
            if free >= NEED_FREE:
                break
            a = self.ask("disk", "Not enough free space",
                         f"Chimera needs about {NEED_FREE / 1e9:.1f} GB free on this drive; there's "
                         f"{free / 1e9:.1f} GB. Free some space, then press Try again.",
                         [{"id": "retry", "label": "Try again", "primary": True}, {"id": "cancel", "label": "Cancel setup"}])
            if a == "cancel":
                raise Cancelled()
        self.frac(.75)
        while not self.online():
            a = self.ask("net", "No internet",
                         "The setup downloads Chimera's packages from pypi.org, and it can't reach it. "
                         "Check the internet connection, then press Try again.",
                         [{"id": "retry", "label": "Try again", "primary": True}, {"id": "cancel", "label": "Cancel setup"}])
            if a == "cancel":
                raise Cancelled()
        self.step_text("This PC is ready")

    def online(self):
        try:
            with socket.create_connection(("pypi.org", 443), timeout=8):
                return True
        except OSError:
            return False

    # ----------------------------------------------------------- 2 close
    def step_close(self):
        w = open_chimera(self.paths)
        if self.plan["mode"] == "install" and not w and not scheduled_runs(self.paths):
            self.step_text("Chimera isn't open")
            return True
        if w:
            self.undo["was_open"] = True
            self._close_window(w)
        self.frac(.5)
        self._wait_scheduled_runs()
        self.frac(.8)
        tasks = chimera_tasks()
        for name, enabled in tasks:                      # no scheduled run may start in the middle of the update
            if enabled:
                set_task(name, False)
                self.undo["tasks"].append(name)
        if self.undo["tasks"]:
            self.say(f"Paused {len(self.undo['tasks'])} Windows scheduled task(s) until the update is done", detail=True)
        self.step_text("Chimera is closed")

    def _close_window(self, w):
        pid = w.get("pid")
        req_at = time.time()
        acknowledged = False
        if w.get("nobeat"):
            req_at = 0
        write_json(os.path.join(self.paths.data, "close_request.json"), {"at": req_at, "by": "setup", "to": self.payload.version})
        self.step_text("Asking Chimera to close when its runs finish…")
        status_path = os.path.join(self.paths.data, "update_status.json")
        t0 = time.time() - (10 if w.get("nobeat") else 0)
        forced_at = None
        while pid_alive(pid) and open_chimera(self.paths):
            self.check_cancel()
            st = read_json(status_path, {}) or {}
            fresh = req_at and st.get("at", 0) >= req_at - 1 and st.get("for") == "close"
            if fresh:
                acknowledged = True
                if st.get("state") == "waiting":
                    busy = ", ".join(st.get("busy") or []) or "a run"
                    self.step_text(f"Waiting for Chimera to finish: {busy}")
                    if self.answered("busy") is None and not (self.question and self.question["id"] == "busy"):
                        self.ask("busy", "Chimera is busy",
                                 f"Chimera is still running: {busy}. The update starts by itself as soon as it "
                                 f"finishes — nothing is stopped halfway.",
                                 [{"id": "wait", "label": "Keep waiting", "primary": True},
                                  {"id": "force", "label": "Stop the runs and close now"},
                                  {"id": "cancel", "label": "Cancel setup"}], wait=False)
                    a = self.answered("busy")
                    if a == "cancel":
                        raise Cancelled()
                    if a == "force" and not forced_at:
                        forced_at = time.time()
                        write_json(os.path.join(self.paths.data, "close_request.json"),
                                   {"at": time.time(), "by": "setup", "to": self.payload.version, "force": True})
                        self.step_text("Stopping Chimera's runs cleanly and closing it…")
                elif st.get("state") == "closing":
                    self.clear_question()
                    self.step_text("Chimera is closing…")
            elif not acknowledged and time.time() - t0 > 10:
                # an older Chimera (before close-for-update) doesn't answer: the user closes it, or we do
                a = self.ask("old_open", "Please close Chimera",
                             "Chimera is open, and this version of it can't close itself for an update. Make sure "
                             "nothing is running in it (a report, loadings, WhatsApp sending), then close it — or "
                             "press Close Chimera for me.",
                             [{"id": "kill", "label": "Close Chimera for me", "primary": True},
                              {"id": "cancel", "label": "Cancel setup"}],
                             poll=lambda: not open_chimera(self.paths))
                if a == "cancel":
                    raise Cancelled()
                if a == "kill":
                    self._end_process(pid)
                acknowledged = True
            time.sleep(0.4)
        self.clear_question()
        # the window has gone; give its browser and Python a moment to let go of their files
        t1 = time.time()
        while pid_alive(pid) and time.time() - t1 < 20:
            time.sleep(0.3)
        if pid_alive(pid):
            self._end_process(pid)

    def _end_process(self, pid):
        if not WIN:
            return
        self.step_text("Closing Chimera…")
        run(["taskkill", "/PID", str(pid), "/T"], timeout=30)
        t = time.time()
        while pid_alive(pid) and time.time() - t < 15:
            time.sleep(0.4)
        if pid_alive(pid):
            run(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=30)

    def _wait_scheduled_runs(self):
        t0 = time.time()
        while True:
            runs = scheduled_runs(self.paths)
            if not runs:
                return
            self.check_cancel()
            mins = int((time.time() - t0) / 60)
            self.step_text(f"A scheduled Chimera run is working — waiting for it to finish ({mins} min)")
            if time.time() - t0 > 45 * 60 and not self.question:
                a = self.ask("sched", "A scheduled run is still going",
                             "A Chimera scheduled run has been working for 45 minutes. Keep waiting for it, or "
                             "cancel the setup and run it later?",
                             [{"id": "wait", "label": "Keep waiting", "primary": True}, {"id": "cancel", "label": "Cancel setup"}],
                             poll=lambda: not scheduled_runs(self.paths))
                if a == "cancel":
                    raise Cancelled()
                t0 = time.time()
            time.sleep(3)

    # ----------------------------------------------------------- 3 backup
    def step_backup(self):
        if not os.path.isdir(self.paths.data) and not os.path.isdir(self.paths.config):
            self.step_text("No data on this PC yet")
            return True
        self.step_text("Copying your databases and settings…")
        dest, n = make_backup(self.paths, self.payload.version, self.frac)
        self.undo["backup"] = dest
        self.step_text(f"{n} files backed up to {os.path.relpath(dest, self.paths.home)}")

    # ----------------------------------------------------------- 4 python
    def step_python(self):
        want = self.payload.python_version
        have = python_version_of(self.paths)
        if have and (not want or have == want):
            self.step_text(f"Python {have} is ready")
            return True
        if not os.path.exists(self.payload.python_zip):
            raise StepFailed("This setup file is incomplete (Python is missing from it). Build it again with "
                             "Build Chimera Setup.bat.")
        self.step_text(f"Unpacking Python {want}…")
        if os.path.isdir(self.paths.python):
            old = self.paths.python + ".old"
            rmtree(old)
            move(self.paths.python, old)
            self.undo["python_old"] = True
        self.undo["new_python"] = True
        tmp = self.paths.python + ".new"
        rmtree(tmp)
        with zipfile.ZipFile(self.payload.python_zip) as z:
            names = z.namelist()
            for i, n in enumerate(names):
                z.extract(n, tmp)
                if i % 20 == 0:
                    self.frac(.4 * i / len(names))
        patch_pth(tmp)
        move(tmp, self.paths.python)
        self.frac(.45)
        self.check_cancel()
        self.step_text("Installing pip…")
        cmd = [self.paths.py(), self.payload.get_pip, "--no-warn-script-location", "--disable-pip-version-check"]
        if os.path.isdir(self.payload.wheels) and os.listdir(self.payload.wheels):
            cmd += ["--no-index", "--find-links", self.payload.wheels]
        r = run(cmd, timeout=600)
        if r.returncode != 0:
            raise StepFailed("Python's package installer (pip) couldn't be set up.", (r.stdout + r.stderr)[-3000:])
        self.frac(1)
        self.step_text(f"Python {want} is ready")

    # ----------------------------------------------------------- 5 packages
    def _pip(self, *args):
        return [self.paths.py(), "-m", "pip", *args, "--disable-pip-version-check", "--no-warn-script-location",
                "--prefer-binary", "--retries", "5", "--timeout", "40"]

    def step_packages(self):
        tmpd = tempfile.mkdtemp(prefix="chimera_setup_")
        req = os.path.join(tmpd, "requirements.txt")
        with open(req, "w", encoding="utf-8") as f:
            f.write(self.payload.requirements())
        try:
            r = run([self.paths.py(), "-m", "pip", "list", "--format", "json", "--disable-pip-version-check"], timeout=120)
            self.undo["packages_before"] = {p["name"].lower(): p["version"] for p in json.loads(r.stdout or "[]")}
        except Exception:
            self.undo["packages_before"] = {}
        while True:
            self.check_cancel()
            self.step_text("Working out which packages are new or changed…")
            rep = os.path.join(tmpd, "report.json")
            r = run(self._pip("install", "-r", req, "--dry-run", "--quiet", "--report", rep), timeout=900)
            if r.returncode != 0:
                if self._retry_packages(r.stdout + r.stderr):
                    continue
            todo = parse_report(rep)
            if not todo:
                self.step_text(f"All {len(self.undo['packages_before']) or ''} packages are up to date".replace("  ", " "))
                shutil.rmtree(tmpd, ignore_errors=True)
                return True
            self.say("To install: " + ", ".join(f"{n} {v}" for n, v in todo), detail=True)
            self.step_text(f"{len(todo)} package{'s' if len(todo) != 1 else ''} to download")
            self.frac(.03)
            prog = PipProgress(len(todo))
            self.undo["packages_changed"] = True
            cmd = self._pip("install", "-r", req, "--progress-bar", "raw")
            ok, out = self._stream(cmd, prog)
            if not ok and "no such option: --progress-bar" in out.lower():
                ok, out = self._stream(self._pip("install", "-r", req, "--progress-bar", "off"), prog)
            if ok:
                break
            if not self._retry_packages(out):
                break
        shutil.rmtree(tmpd, ignore_errors=True)
        self.step_text(f"{len(todo)} package{'s' if len(todo) != 1 else ''} installed")

    def _stream(self, cmd, prog):
        tail = []
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                     encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        last = 0
        for line in self.proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            if not PipProgress.RX_RAW.search(line):
                tail.append(line)
                tail = tail[-60:]
                self.say(line, detail=True)
            prog.feed(line)
            if time.time() - last > .1:
                last = time.time()
                self.frac(.03 + .97 * prog.fraction())
                self.step_text(prog.words)
        rc = self.proc.wait()
        self.proc = None
        self.check_cancel()
        return rc == 0, "\n".join(tail)

    def _retry_packages(self, output):
        a = self.ask("pip", "Packages couldn't be downloaded",
                     "Some packages couldn't be downloaded or installed — usually the internet dropped. "
                     "Press Try again, or cancel (Chimera stays as it was).\n\n" + "\n".join(output.strip().splitlines()[-6:]),
                     [{"id": "retry", "label": "Try again", "primary": True}, {"id": "cancel", "label": "Cancel setup"}])
        if a == "cancel":
            raise Cancelled()
        return True

    # ----------------------------------------------------------- 6 files
    def step_files(self):
        new = self.paths.app + ".new"
        rmtree(new)
        self.step_text("Unpacking Chimera's files…")
        with zipfile.ZipFile(self.payload.app_zip) as z:
            names = z.namelist()
            for i, n in enumerate(names):
                z.extract(n, new)
                if i % 25 == 0:
                    self.frac(.8 * i / max(1, len(names)))
        self.check_cancel()
        if os.path.isdir(self.paths.app):
            old = self.paths.app + ".old"
            rmtree(old)
            move(self.paths.app, old)
            self.undo["app_old"] = True
        move(new, self.paths.app)
        if os.path.exists(self.payload.uninstaller):
            shutil.copy2(self.payload.uninstaller, os.path.join(self.paths.install, "uninstall.ps1"))
        self.step_text(f"Chimera {self.payload.version}'s files are in place")

    # ----------------------------------------------------------- 7 upgrade
    def step_upgrade(self):
        if not os.path.isdir(self.paths.data):
            self.step_text("New databases are made the first time Chimera opens")
            return True
        self.step_text("Upgrading your databases with the new version…")
        self.undo["upgraded"] = True
        checker = os.path.join(self.paths.app, "backend", "upgrade_check.py")
        if not os.path.exists(checker):
            self.step_text("This version has no database check")
            return True
        out = os.path.join(tempfile.gettempdir(), f"chimera_upgrade_{os.getpid()}.json")
        try:
            r = run([self.paths.py(), checker, "--out", out], timeout=300, cwd=os.path.join(self.paths.app, "backend"),
                    env=dict(os.environ, CHIMERA_SETUP="1"))
        except subprocess.TimeoutExpired:
            raise StepFailed("The new version's database upgrade didn't finish in 5 minutes.")
        res = read_json(out, {}) or {}
        try:
            os.remove(out)
        except OSError:
            pass
        for line in res.get("done", []):
            self.say("  " + line, detail=True)
        if r.returncode != 0 or not res.get("ok"):
            raise StepFailed("The new version couldn't open your data: " + (res.get("error") or "see the details"),
                             (res.get("detail") or "") + "\n" + (r.stdout + r.stderr)[-2000:])
        self.step_text(f"Your data works with {self.payload.version} ({len(res.get('done', []))} checks)")

    # ----------------------------------------------------------- 8 finish
    def step_finish(self):
        p = self.paths
        icon = os.path.join(p.app, "frontend", "assets", "chimera.ico")
        target, args = p.py(windowless=True), f'"{os.path.join(p.app, "backend", "app.py")}"'
        start, desk = shortcut_paths()
        if start:
            self.step_text("Making the shortcuts…")
            had_desk = os.path.exists(desk)
            make_shortcut(start, target, args, p.app, icon)
            if self.opts.get("desktop") or (self.plan["mode"] != "install" and had_desk):
                make_shortcut(desk, target, args, p.app, icon)
        self.frac(.3)
        # the first setup's packed Chimera.exe: it has been replaced, so it goes
        if self.plan.get("from_kind") == "inno":
            for name in ("Chimera.exe", "_internal", "unins000.exe", "unins000.dat"):
                f = os.path.join(p.install, name)
                if os.path.isdir(f):
                    rmtree(f)
                elif os.path.exists(f):
                    try:
                        os.remove(f)
                    except OSError:
                        pass
            reg_delete(INNO_KEY)
        size_kb = 0
        for root, _, files in os.walk(p.install):
            for fn in files:
                try:
                    size_kb += os.path.getsize(os.path.join(root, fn)) // 1024
                except OSError:
                    pass
        reg_set_uninstall({
            "DisplayName": "Chimera", "DisplayVersion": self.payload.version, "Publisher": "Chimera — SFA Management System",
            "DisplayIcon": icon, "InstallLocation": p.install, "EstimatedSize": int(size_kb), "NoModify": 1, "NoRepair": 1,
            "UninstallString": f'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File '
                               f'"{os.path.join(p.install, "uninstall.ps1")}"',
        })
        write_json(p.info, {"version": self.payload.version, "python": python_version_of(p) or self.payload.python_version,
                            "installed_at": datetime.now().isoformat(timespec="seconds"), "previous": self.plan.get("from", "")})
        self.frac(.55)
        self.step_text("Pointing Windows' scheduled runs at the new Chimera…")
        self._sync_tasks()
        self.frac(.85)
        for old in (p.app + ".old", p.python + ".old"):
            rmtree(old)
        self.undo["app_old"] = self.undo["python_old"] = False
        self.step_text("All done")

    def _sync_tasks(self):
        if not WIN:
            return
        code = ("import json, sys; sys.path.insert(0, r'%s'); import scheduler; "
                "print(json.dumps(scheduler.sync_windows_tasks()))") % os.path.join(self.paths.app, "backend")
        try:
            r = run([self.paths.py(), "-c", code], timeout=180, cwd=os.path.join(self.paths.app, "backend"))
            res = json.loads((r.stdout or "").strip().splitlines()[-1])
            for m in res.get("messages", []):
                self.say("  " + m, detail=True)
            self.undo["tasks"] = []                      # sync set each task on/off to match Chimera's settings
        except Exception as e:
            self.say(f"Couldn't update the scheduled tasks ({e}) — turning the old ones back on", detail=True)
            for name in self.undo["tasks"]:
                set_task(name, True)
            self.undo["tasks"] = []

    # ----------------------------------------------------------- putting it back
    def rollback(self):
        """Undo whatever this run changed; -> plain-words list of what was put back."""
        p, u, done = self.paths, self.undo, []
        try:
            if u["app_old"] and os.path.isdir(p.app + ".old"):
                rmtree(p.app)
                move(p.app + ".old", p.app)
                done.append("Chimera's previous files")
            rmtree(p.app + ".new")
            if u["python_old"] and os.path.isdir(p.python + ".old"):
                rmtree(p.python)
                move(p.python + ".old", p.python)
                done.append("the previous Python and packages")
            elif u["new_python"] and self.plan["mode"] == "install":
                rmtree(p.python)
            elif u["packages_changed"] and u["packages_before"]:
                self._restore_packages()
                done.append("the previous package versions")
            rmtree(p.python + ".new")
            if u["upgraded"] and u["backup"]:
                n = restore_backup(p, u["backup"])
                done.append(f"your data from the backup ({n} files)")
            for name in u["tasks"]:
                set_task(name, True)
            if u["tasks"]:
                done.append("the Windows scheduled tasks")
            u["tasks"] = []
            if self.plan["mode"] == "install" and not os.path.exists(p.info):
                for f in ("app", "uninstall.ps1"):
                    path = os.path.join(p.install, f)
                    rmtree(path) if os.path.isdir(path) else (os.path.exists(path) and os.remove(path))
            if u["was_open"]:
                self._launch_previous()
                done.append("reopened Chimera")
        except Exception as e:
            self.log.info("Rollback problem: %s", e)
            done.append(f"(not everything could be put back: {e} — the backup is in {u['backup'] or 'no backup'})")
        self.log.info("Rolled back: %s", done)
        return done

    def _restore_packages(self):
        before = self.undo["packages_before"]
        try:
            r = run([self.paths.py(), "-m", "pip", "list", "--format", "json", "--disable-pip-version-check"], timeout=120)
            now = {x["name"].lower(): x["version"] for x in json.loads(r.stdout or "[]")}
        except Exception:
            return
        changed = [f"{n}=={v}" for n, v in before.items() if now.get(n) != v]
        if changed:
            self.say("Putting back: " + ", ".join(changed), detail=True)
            try:
                run(self._pip("install", *changed), timeout=1200)
            except Exception as e:
                self.log.info("Couldn't put the packages back: %s", e)

    def _launch_previous(self):
        old_exe = os.path.join(self.paths.install, "Chimera.exe")
        if os.path.exists(old_exe):
            self._spawn([old_exe])
        elif os.path.exists(os.path.join(self.paths.app, "backend", "app.py")) and os.path.exists(self.paths.py(True)):
            self._spawn([self.paths.py(True), os.path.join(self.paths.app, "backend", "app.py")])

    def launch(self):
        self._spawn([self.paths.py(windowless=True), os.path.join(self.paths.app, "backend", "app.py")])

    def _spawn(self, cmd):
        if not WIN:
            return
        try:
            subprocess.Popen(cmd, cwd=self.paths.app if os.path.isdir(self.paths.app) else self.paths.install,
                             creationflags=0x00000008 | 0x00000200, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            self.log.info("Couldn't start Chimera: %s", e)
