"""
upgrade_check.py — run by Chimera's setup (installer/setup_engine.py) right after an update's files are in place,
with Chimera closed:

  1. upgrades your databases the same way Chimera does when it opens: db.init_db() and every store's
     init_schema() add the new tables and columns and keep every row (CREATE TABLE IF NOT EXISTS, ALTER TABLE …)
  2. imports the new code with the packages that were just installed, so a broken update shows up now —
     while the setup can still put the old version and the backup back — not when you next open Chimera.

  python upgrade_check.py --out result.json      ->  {"ok": true, "done": [...]}  or  {"ok": false, "error", "detail"}

It doesn't start anything, log in anywhere or change runs; mark_interrupted() etc. are left for Chimera itself.
"""
import importlib
import json
import os
import re
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

PACKAGES = ["webview", "playwright", "pandas", "openpyxl", "reportlab", "pypdfium2", "PIL"]


def stores():
    """Backend modules with a top-level init_schema() (found by reading the files, so new stores are included)."""
    out = []
    for fn in sorted(os.listdir(HERE)):
        if not fn.endswith(".py") or fn in ("upgrade_check.py", "app.py"):
            continue
        try:
            with open(os.path.join(HERE, fn), encoding="utf-8") as f:
                if re.search(r"^def init_schema\(\s*\)", f.read(), re.M):
                    out.append(fn[:-3])
        except OSError:
            pass
    return out


def main(argv):
    out_path = argv[argv.index("--out") + 1] if "--out" in argv else None
    done, res = [], {"ok": False}
    step = ""
    try:
        step = "the main database"
        import db
        db.init_db()
        done.append("chimera.db: tables and columns up to date")
        for name in stores():
            step = name
            importlib.import_module(name).init_schema()
            done.append(f"{name}: up to date")
        for pkg in PACKAGES:
            step = f"the {pkg} package"
            importlib.import_module(pkg)
        done.append("packages load: " + ", ".join(PACKAGES))
        step = "Chimera's code (api.py)"
        importlib.import_module("api")
        done.append("Chimera's code loads")
        res = {"ok": True, "done": done}
    except Exception as e:
        res = {"ok": False, "done": done, "error": f"{step}: {type(e).__name__}: {e}", "detail": traceback.format_exc()}
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(res, f)
    else:
        print(json.dumps(res, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
