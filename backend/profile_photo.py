"""
profile_photo.py — the developer photo on About & Support (the round picture next to "Binusha Liyanage").

  ~/Chimera/data/profile_photo.jpg      the photo chosen in Chimera (click the picture, or drop a photo on it)
  frontend/assets/developer-photo.jpg   one shipped with Chimera (used when none was chosen on this PC)
  neither                               the "BL" monogram

Every photo is turned upright (phone pictures), cut to a square from the middle and saved at 360 x 360.
"""
import base64
import io
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PHOTO = os.path.join(os.path.expanduser("~"), "Chimera", "data", "profile_photo.jpg")
BUNDLED = os.path.join(HERE, "..", "frontend", "assets", "developer-photo.jpg")
SIZE = 360
MAX_BYTES = 25 * 1024 * 1024
TYPES = ("Pictures (*.jpg;*.jpeg;*.png;*.webp;*.bmp)", "All files (*.*)")


def get():
    """-> {'ok': True, 'src': data URL or '', 'custom': chosen on this PC}"""
    for path, custom in ((PHOTO, True), (BUNDLED, False)):
        if os.path.exists(path):
            with open(path, "rb") as f:
                return {"ok": True, "src": "data:image/jpeg;base64," + base64.b64encode(f.read()).decode(), "custom": custom}
    return {"ok": True, "src": "", "custom": False}


def _save(raw):
    from PIL import Image, ImageOps
    if len(raw) > MAX_BYTES:
        return {"ok": False, "message": "That picture is too big (over 25 MB)."}
    try:
        im = Image.open(io.BytesIO(raw))
        im = ImageOps.exif_transpose(im).convert("RGB")
    except Exception:
        return {"ok": False, "message": "That file isn't a picture Chimera can open (use JPG, PNG or WEBP)."}
    side = min(im.size)
    left, top = (im.width - side) // 2, max(0, (im.height - side) // 3)    # a little above the middle: faces
    im = im.crop((left, top, left + side, top + side)).resize((SIZE, SIZE), Image.LANCZOS)
    os.makedirs(os.path.dirname(PHOTO), exist_ok=True)
    tmp = PHOTO + ".tmp"
    im.save(tmp, "JPEG", quality=90, optimize=True)
    os.replace(tmp, PHOTO)
    return get()


def set_from_file(path):
    try:
        with open(path, "rb") as f:
            return _save(f.read())
    except OSError as e:
        return {"ok": False, "message": f"Couldn't read that file: {e}"}


def set_from_data(data_url):
    """A photo dropped on the picture (the screen sends it as a data: URL)."""
    try:
        raw = base64.b64decode(str(data_url).split(",", 1)[-1])
    except Exception:
        return {"ok": False, "message": "That picture couldn't be read."}
    return _save(raw)


def remove():
    try:
        os.remove(PHOTO)
    except OSError:
        pass
    return get()
