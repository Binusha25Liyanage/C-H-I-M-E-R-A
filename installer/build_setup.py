"""
build_setup.py — makes Output\\Chimera_Setup_<version>.exe (run by "Build Chimera Setup.bat"; Windows only).

  py installer\\build_setup.py --version 1.0.4

1. packs Chimera's files (backend\\, frontend\\, requirements.txt) into payload\\app.zip — never your data, logins or
   API keys (they live in %USERPROFILE%\\Chimera, outside the project)
2. downloads, once, the Python that Chimera runs on (the "embeddable" one from python.org, the same version as the
   Python building this) and pip — cached in installer\\_cache\\ for the next build
3. packs the setup window (setup_app.py + setup_ui\\ with the intro film) and all of that into ONE .exe (PyInstaller)

The PC that installs needs internet: the setup downloads Chimera's packages (pandas, playwright…) there, so the
.exe stays small and always gets packages that fit that PC.
"""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CACHE = os.path.join(HERE, "_cache")
STAGE = os.path.join(HERE, "_stage")
OUT = os.path.join(ROOT, "Output")
SKIP_NAMES = {"__pycache__", ".pytest_cache", "sfa_config.json", "claude_api.json", "gemini_api.json"}
SKIP_EXT = {".pyc", ".pyo", ".db", ".sqlite", ".log"}
ASSETS = ["chimera-logo-round.png", "chimera-logo-mono.png", "chimera.ico"]


def say(msg):
    print("      " + msg, flush=True)


def fetch(url, dest):
    if os.path.exists(dest) and os.path.getsize(dest) > 0:
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    say(f"downloading {url}")
    tmp = dest + ".part"
    with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f)
    os.replace(tmp, dest)
    return dest


def pack_app(dest, version):
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for top in ("backend", "frontend"):
            for dirpath, dirs, files in os.walk(os.path.join(ROOT, top)):
                dirs[:] = [d for d in dirs if d not in SKIP_NAMES]
                for fn in files:
                    if fn in SKIP_NAMES or os.path.splitext(fn)[1].lower() in SKIP_EXT:
                        continue
                    full = os.path.join(dirpath, fn)
                    z.write(full, os.path.relpath(full, ROOT).replace(os.sep, "/"))
                    n += 1
        z.write(os.path.join(ROOT, "requirements.txt"), "requirements.txt")
        z.writestr("VERSION", version + "\n")
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    a = ap.parse_args()
    if os.name != "nt":
        sys.exit("Build the setup on Windows (PyInstaller makes programs for the system it runs on).")
    pyver = platform.python_version()
    if "a" in pyver or "b" in pyver or "rc" in pyver:
        sys.exit(f"Python {pyver} is a preview — build with a released Python.")

    shutil.rmtree(STAGE, ignore_errors=True)
    payload, ui = os.path.join(STAGE, "payload"), os.path.join(STAGE, "setup_ui")
    os.makedirs(payload)
    print(" a  Chimera's files")
    n = pack_app(os.path.join(payload, "app.zip"), a.version)
    say(f"{n} files in app.zip")
    with open(os.path.join(payload, "version.json"), "w", encoding="utf-8") as f:
        json.dump({"version": a.version, "python": pyver, "built": datetime.now().isoformat(timespec="seconds")}, f)
    for fn in ("whats_new.txt", "uninstall.ps1"):
        shutil.copy2(os.path.join(HERE, fn), payload)

    print(f" b  Python {pyver} for Chimera, and pip")
    embed = fetch(f"https://www.python.org/ftp/python/{pyver}/python-{pyver}-embed-amd64.zip",
                  os.path.join(CACHE, f"python-{pyver}-embed-amd64.zip"))
    zipfile.ZipFile(embed).testzip()
    shutil.copy2(embed, os.path.join(payload, "python-embed.zip"))
    shutil.copy2(fetch("https://bootstrap.pypa.io/get-pip.py", os.path.join(CACHE, "get-pip.py")), payload)
    wheels = os.path.join(payload, "wheels")
    r = subprocess.run([sys.executable, "-m", "pip", "download", "pip", "setuptools", "wheel", "--only-binary", ":all:",
                        "-d", wheels, "-q", "--disable-pip-version-check"])
    if r.returncode != 0:
        say("pip's own files couldn't be downloaded now — the setup will download pip on the PC instead")
        shutil.rmtree(wheels, ignore_errors=True)

    print(" c  The setup window and the intro film")
    shutil.copytree(os.path.join(HERE, "setup_ui"), ui)
    for fn in ASSETS:
        shutil.copy2(os.path.join(ROOT, "frontend", "assets", fn), ui)
    if not os.path.exists(os.path.join(ui, "intro.mp4")):
        say("installer\\setup_ui\\intro.mp4 is missing — the setup opens without the intro film")

    print(" d  Packing Chimera_Setup_%s.exe (a few minutes)" % a.version)
    sep = ";"
    args = [os.path.join(HERE, "setup_app.py"), "--name", f"Chimera_Setup_{a.version}", "--onefile", "--windowed",
            "--noconfirm", "--clean", "--distpath", OUT, "--workpath", os.path.join(STAGE, "build"),
            "--specpath", STAGE, "--paths", HERE, "--hidden-import", "setup_engine",
            "--add-data", f"{payload}{sep}payload", "--add-data", f"{ui}{sep}setup_ui",
            "--icon", os.path.join(ROOT, "frontend", "assets", "chimera.ico")]
    import importlib.util
    for pkg in ("webview", "clr_loader", "pythonnet"):
        if importlib.util.find_spec(pkg) is not None:
            args += ["--collect-all", pkg]
    import PyInstaller.__main__
    PyInstaller.__main__.run(args)
    exe = os.path.join(OUT, f"Chimera_Setup_{a.version}.exe")
    if not os.path.exists(exe):
        sys.exit("PyInstaller finished but the setup .exe isn't there — see the lines above.")
    shutil.rmtree(STAGE, ignore_errors=True)
    print()
    print(f"    {exe}  ({os.path.getsize(exe) / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
