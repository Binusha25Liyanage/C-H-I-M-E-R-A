"""About & Support's developer photo (backend/profile_photo.py): chosen, dropped, removed — with a made-up picture."""
import base64
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"))
import profile_photo as PP  # noqa: E402


def picture(w=800, h=500):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (w, h), (180, 20, 30)).save(b, "PNG")
    return b.getvalue()


class ProfilePhotoTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = [mock.patch.object(PP, "PHOTO", os.path.join(self.d, "data", "profile_photo.jpg")),
                  mock.patch.object(PP, "BUNDLED", os.path.join(self.d, "none.jpg"))]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_choose_drop_remove(self):
        self.assertEqual(PP.get(), {"ok": True, "src": "", "custom": False})          # BL monogram
        f = os.path.join(self.d, "me.png")
        with open(f, "wb") as fh:
            fh.write(picture())
        r = PP.set_from_file(f)
        self.assertTrue(r["ok"] and r["custom"] and r["src"].startswith("data:image/jpeg;base64,"))
        from PIL import Image
        self.assertEqual(Image.open(PP.PHOTO).size, (PP.SIZE, PP.SIZE))              # square, 360 x 360
        r = PP.set_from_data("data:image/png;base64," + base64.b64encode(picture(300, 900)).decode())
        self.assertTrue(r["ok"])
        self.assertFalse(PP.set_from_data("data:image/png;base64," + base64.b64encode(b"not a picture").decode())["ok"])
        self.assertEqual(PP.remove()["src"], "")


if __name__ == "__main__":
    unittest.main()
