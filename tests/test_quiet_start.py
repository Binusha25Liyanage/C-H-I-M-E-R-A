"""
Starting Chimera without a console window (Run Chimera.vbs / pythonw): Python has nowhere to print, so its output
goes to ~/Chimera/logs/console.log, and if Chimera can't start, the reason is saved to last_crash.txt (Run
Chimera.vbs shows it in a message box) and it exits with an error code.
Run:  py -m unittest tests.test_quiet_start -v
"""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


class QuietStartTest(unittest.TestCase):
    def test_missing_package_is_reported_without_a_console(self):
        home, broken = tempfile.mkdtemp(), tempfile.mkdtemp()
        with open(os.path.join(broken, "webview.py"), "w") as f:
            f.write('raise ImportError("No module named webview (test)")\n')
        code = ("import sys, runpy; sys.stdout = None; sys.stderr = None; "
                f"sys.path[:0] = [{broken!r}, {os.path.join(ROOT, 'backend')!r}]; sys.argv = ['app.py']; "
                f"runpy.run_path({os.path.join(ROOT, 'backend', 'app.py')!r}, run_name='__main__')")
        env = dict(os.environ, HOME=home, USERPROFILE=home)
        r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        logs = os.path.join(home, "Chimera", "logs")
        with open(os.path.join(logs, "last_crash.txt"), encoding="utf-8") as f:
            self.assertIn("No module named webview (test)", f.read())
        with open(os.path.join(logs, "console.log"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("===== Chimera started", text)
        self.assertIn("No module named webview (test)", text)

    def test_launcher_files(self):
        with open(os.path.join(ROOT, "Run Chimera.vbs"), encoding="utf-8") as f:
            vbs = f.read()
        self.assertIn("sh.Run(exe & \" \" & app & args, 1, True)", vbs)     # normal window style (0 = Chimera invisible)
        self.assertNotIn("args, 0, True", vbs)
        self.assertIn("last_crash.txt", vbs)
        with open(os.path.join(ROOT, "Create Desktop Shortcut.vbs"), encoding="utf-8") as f:
            self.assertIn('"\\Run Chimera.vbs"', f.read())


if __name__ == "__main__":
    unittest.main()
