"""
screen_text.py — reads the text in a small picture (an area you cropped on a WhatsApp photo).

Uses Windows' own text recognition (Windows.Media.Ocr, built into Windows 10/11: free, offline, no key), through the
pywinrt packages in requirements.txt. invoice_in() then turns what was read into an invoice number, fixing the usual
mix-ups (O for 0, I or l for 1, | or \\ for /, stray spaces).
"""
import io
import re
import sys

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


def available():
    """-> (True, '') or (False, why) — whether Windows text recognition can be used on this PC."""
    if sys.platform != "win32":
        return False, "Windows text recognition only works on Windows."
    if not _winrt():
        return False, "Windows text recognition isn't installed yet — run: py -m pip install -r requirements.txt"
    return True, ""


def _bigger(png):
    """Small crops read better at 2-3x size, on white."""
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(png)).convert("RGB")
        k = 3 if im.height < 60 else 2 if im.height < 160 else 1
        if k > 1:
            im = im.resize((im.width * k, im.height * k), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "PNG")
        return out.getvalue()
    except Exception:
        return png


async def windows_ocr(png):
    """PNG bytes -> the text Windows reads in it (lines joined with newlines). Raises RuntimeError with a plain reason."""
    ok, why = available()
    if not ok:
        raise RuntimeError(why)
    OcrEngine, BitmapDecoder, SoftwareBitmap, BitmapPixelFormat, Stream, DataWriter, Language = _winrt()
    data = _bigger(png)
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
