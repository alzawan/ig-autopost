import os
import struct
import sys
import tempfile
import unittest
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import post  # noqa: E402


def fake_jpeg(path, width, height, pad=0):
    """JPEG minimal: SOI + APP0 + SOF0 (cukup untuk dibaca ukurannya)."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00" + b"\x00" * 9
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"
    with open(path, "wb") as f:
        f.write(b"\xff\xd8" + app0 + sof + b"\x00" * pad + b"\xff\xd9")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = post.QUEUE
        post.QUEUE = self.tmp.name

    def tearDown(self):
        post.QUEUE = self.old
        self.tmp.cleanup()

    def folder(self, name, images=((1080, 1350),), caption="Halo"):
        p = os.path.join(post.QUEUE, name)
        os.makedirs(p)
        for i, (w, h) in enumerate(images, 1):
            fake_jpeg(os.path.join(p, f"{i:02d}.jpg"), w, h)
        if caption is not None:
            with open(os.path.join(p, "caption.txt"), "w", encoding="utf-8") as f:
                f.write(caption)
        return p


class TestJpeg(Base):
    def test_size(self):
        p = os.path.join(post.QUEUE, "a.jpg")
        fake_jpeg(p, 1080, 1350)
        self.assertEqual(post.jpeg_size(p), (1080, 1350))

    def test_png_renamed(self):
        p = os.path.join(post.QUEUE, "a.jpg")
        with open(p, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
        with self.assertRaises(post.Invalid):
            post.jpeg_size(p)


class TestFolder(Base):
    def test_valid_single(self):
        self.folder("2026-12-01")
        images, caption = post.load_folder("2026-12-01")
        self.assertEqual(images, ["01.jpg"])
        self.assertEqual(caption, "Halo")

    def test_carousel_ok(self):
        self.folder("2026-12-01", images=[(1080, 1080)] * 3)
        self.assertEqual(len(post.load_folder("2026-12-01")[0]), 3)

    def test_too_tall(self):
        self.folder("2026-12-01", images=[(1080, 1920)])  # 9:16 ditolak IG
        with self.assertRaisesRegex(post.Invalid, "rasio"):
            post.load_folder("2026-12-01")

    def test_too_many(self):
        self.folder("2026-12-01", images=[(1080, 1350)] * 11)
        with self.assertRaisesRegex(post.Invalid, "maksimal 10"):
            post.load_folder("2026-12-01")

    def test_png_present(self):
        p = self.folder("2026-12-01")
        open(os.path.join(p, "02.png"), "wb").close()
        with self.assertRaisesRegex(post.Invalid, "format"):
            post.load_folder("2026-12-01")

    def test_hashtags(self):
        self.folder("2026-12-01", caption=" ".join(f"#tag{i}" for i in range(31)))
        with self.assertRaisesRegex(post.Invalid, "hashtag"):
            post.load_folder("2026-12-01")

    def test_caption_length(self):
        self.folder("2026-12-01", caption="a" * 2201)
        with self.assertRaisesRegex(post.Invalid, "2200"):
            post.load_folder("2026-12-01")

    def test_no_caption_ok(self):
        self.folder("2026-12-01", caption=None)
        self.assertEqual(post.load_folder("2026-12-01")[1], "")


class TestQueue(Base):
    def test_folder_date(self):
        self.assertEqual(post.folder_date("2026-12-01"), date(2026, 12, 1))
        self.assertEqual(post.folder_date("2026-12-01-promo"), date(2026, 12, 1))
        self.assertIsNone(post.folder_date("draft"))
        self.assertIsNone(post.folder_date("2026-13-01"))

    def test_next_folder_skips_future_and_unknown(self):
        self.folder("2000-01-02")
        self.folder("2000-01-01")
        self.folder("2999-01-01")
        self.folder("000")
        self.assertEqual(post.next_folder(), "2000-01-01")

    def test_next_folder_none(self):
        self.folder("2999-01-01")
        self.assertIsNone(post.next_folder())


if __name__ == "__main__":
    unittest.main()
