"""
screen_text.py — reads the text in a small picture (an area you cropped on a WhatsApp photo).

Uses Windows' own text recognition (Windows.Media.Ocr, built into Windows 10/11: free, offline, no key):
  1. through the pywinrt packages in requirements.txt, when they're installed, or else
  2. through Windows PowerShell, which reaches the same text recognition with nothing to install — so ✂ Read works
     even when "py -m pip install -r requirements.txt" couldn't install the winrt packages.
invoice_in() then turns what was read into an invoice number, fixing the usual mix-ups (O for 0, I or l for 1,
| or \\ for /, stray spaces).
"""
import asyncio
import io
import os
import re
import subprocess
import sys
import tempfile
import time

_INV_RE = re.compile(r"^(?:[A-Z]{2,8}/)?INV(?:/\d{1,10}){3,7}$")    # INV/… or e.g. SMMT/INV/…
# letters text recognition often reads for digits on printed bills / phone screenshots
_DIGIT = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "i": "1", "L": "1", "|": "1", "!": "1",
                        "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "G": "6", "T": "7"})


def _winrt():
    """-> (OcrEngine, BitmapDecoder, SoftwareBitmap, BitmapPixelFormat, InMemoryRandomAccessStream, DataWriter, Language)"""
    for base in ("winrt.windows", "winsdk.windows"):
        try:
            ocr = __import__(f"{base}.media.ocr", fromlist=["OcrEngine"])
            img = __import__(f"{base}.graphics.imaging", fromlist=["BitmapDecoder"])
            st = __import__(f"{base}.storage.streams", fromlist=["DataWriter"])
            try:
                glob = __import__(f"{base}.globalization", fromlist=["Language"])
                lang = glob.Language
            except ImportError:
                lang = None
            return (ocr.OcrEngine, img.BitmapDecoder, img.SoftwareBitmap, img.BitmapPixelFormat,
                    st.InMemoryRandomAccessStream, st.DataWriter, lang)
        except ImportError:
            continue
    return None


def _powershell():
    """Windows PowerShell 5.1 (powershell.exe — it can load Windows' own components; PowerShell 7 can't), or ''."""
    p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return p if os.path.exists(p) else ""


def available():
    """-> (True, '') or (False, why) — whether Windows text recognition can be used on this PC."""
    if sys.platform != "win32":
        return False, "Windows text recognition only works on Windows."
    if not _winrt() and not _powershell():
        return False, "Windows text recognition can't be reached (no winrt packages and no Windows PowerShell)."
    return True, ""


# Windows PowerShell reads the picture with Windows.Media.Ocr (the same text recognition the winrt packages use)
_PS_OCR = r"""
param([string]$Path)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $null = $task.Wait(-1); $task.Result }
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('en-US')) }
if (-not $engine) { Write-Output '__CHIMERA_NO_LANGUAGE__'; exit 3 }
$result = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
$stream.Dispose()
foreach ($line in $result.Lines) { Write-Output $line.Text }
"""


def _ocr_by_powershell(data):
    """PNG bytes -> text, through Windows PowerShell (no Python packages needed)."""
    d = tempfile.gettempdir()
    stamp = f"{os.getpid()}_{int(time.time() * 1000)}"
    img, script = os.path.join(d, f"chimera_ocr_{stamp}.png"), os.path.join(d, "chimera_ocr.ps1")
    with open(img, "wb") as f:
        f.write(data)
    with open(script, "w", encoding="utf-8-sig") as f:
        f.write(_PS_OCR)
    try:
        r = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script, "-Path", img],
                           capture_output=True, timeout=45, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise RuntimeError("Windows text recognition took too long — try a smaller box around the number.")
    finally:
        try:
            os.remove(img)
        except OSError:
            pass
    out = r.stdout.decode("utf-8", "replace").strip()
    if "__CHIMERA_NO_LANGUAGE__" in out:
        raise RuntimeError("Windows has no text-recognition language installed (add English in Settings › Time & language).")
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("Windows text recognition failed: " + (err[0][:200] if err else f"code {r.returncode}"))
    return "\n".join(l.strip() for l in out.splitlines() if l.strip())


def _bigger(png, turn=0):
    """Small crops read better at 2-3x size, on white. turn: degrees to rotate first (counter-clockwise)."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("RGB")
        if turn:
            im = im.rotate(turn, expand=True)
        short = min(im.width, im.height)
        k = 3 if short < 60 else 2 if short < 160 else 1
        if k > 1:
            im = im.resize((im.width * k, im.height * k), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "PNG")
        return out.getvalue()
    except Exception:
        return png


async def windows_ocr(png):
    """PNG bytes -> the text Windows reads in it (lines joined with newlines). Raises RuntimeError with a plain reason.
    Windows only reads text that runs left to right, so a photo taken sideways (the invoice number running up or down
    the screen) or upside down is also read turned a quarter, three quarters and half way round — the first reading
    that holds an invoice number wins, otherwise the one with the most text."""
    ok, why = available()
    if not ok:
        raise RuntimeError(why)
    best = ""
    try:
        from PIL import Image
        w, h = Image.open(io.BytesIO(png)).size
    except Exception:
        w, h = 1, 0
    turns = (270, 90, 0, 180) if h > w * 1.3 else (0, 270, 90, 180)       # tall box: the number probably runs sideways
    for turn in turns:
        text = await _ocr_once(_bigger(png, turn))
        if invoice_in(text)[0]:
            return text
        if len(text.strip()) > len(best.strip()):
            best = text
    return best


async def _ocr_once(data):
    if _winrt():
        try:
            return await _ocr_by_winrt(data)
        except Exception:
            if not _powershell():
                raise
    return await asyncio.to_thread(_ocr_by_powershell, data)       # no winrt packages: Windows PowerShell does it


async def _ocr_by_winrt(data):
    OcrEngine, BitmapDecoder, SoftwareBitmap, BitmapPixelFormat, Stream, DataWriter, Language = _winrt()
    stream = Stream()
    try:
        await stream.write_async(data)                    # pywinrt takes bytes as a buffer
    except TypeError:
        w = DataWriter()
        w.write_bytes(data)
        await stream.write_async(w.detach_buffer())
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bmp = await decoder.get_software_bitmap_async()
    try:                                                  # the text reader wants 8-bit BGRA (or gray)
        bmp = SoftwareBitmap.convert(bmp, BitmapPixelFormat.BGRA8)
    except Exception:
        pass
    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None and Language is not None:
        engine = OcrEngine.try_create_from_language(Language("en-US"))
    if engine is None:
        raise RuntimeError("Windows has no text-recognition language installed (add English in Settings › Time & language).")
    res = await engine.recognize_async(bmp)
    return "\n".join(line.text for line in res.lines).strip()


def invoice_in(text):
    """Text read from a crop -> (invoice number or '', the text cleaned up for the box)."""
    raw = " ".join((text or "").split())
    if not raw:
        return "", ""
    t = raw.replace("\\", "/").replace("|", "/")
    # "INV" as read (INV / 1NV / lNV / INY / IMV), then digit groups split by / (spaces only around the slashes)
    g = r"[0-9OoDQIilL!SsBZzGT]+"
    grp = rf"{g}(?:\s*[/.:;-]\s*{g}){{2,7}}"
    m = re.search(rf"(?:([A-Za-z]{{2,8}})\s*[/|]\s*)?[I1lL][NM][VY]\s*[/.:;-]?\s*({grp})", t)
    prefix = (m.group(1) or "").upper() if m else ""
    if prefix in ("NO", "INV"):        # "Invoice No: INV/…" — not a prefix of the number
        prefix = ""
    tail = m.group(2) if m else None
    if tail is None:                                                     # the number without its INV part
        m = re.search(r"\d{3,}\s*/\s*\d+\s*/\s*\d+(?:\s*/\s*\d+)*", t)
        tail = m.group(0) if m else None
    if tail is None:
        return "", raw[:80]
    parts = [p.translate(_DIGIT) for p in re.split(r"\s*[/.:;-]\s*", tail) if p]
    inv = (prefix + "/" if prefix else "") + "INV/" + "/".join(parts)
    if _INV_RE.match(inv):
        return inv, inv
    return "", raw[:80]
