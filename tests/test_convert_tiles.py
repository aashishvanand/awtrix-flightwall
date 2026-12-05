"""convert_tiles.py on synthetic images: sizes, validation, exit status, erode parity."""
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import convert_tiles as ct  # noqa: E402


def synthetic_logo(path):
    """A transparent canvas with a coloured fin and an inner emblem."""
    img = Image.new("RGBA", (200, 300), (0, 0, 0, 0))
    a = np.array(img)
    a[40:280, 30:170] = (200, 20, 40, 255)
    a[120:180, 70:130] = (250, 220, 0, 255)
    Image.fromarray(a).save(path, "WEBP", lossless=True)


class Convert(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.src = os.path.join(self.dir, "zz.webp")
        synthetic_logo(self.src)

    def test_sizes(self):
        for mode in ct.MODES:
            for size in (8, 16, 24):
                buf = io.BytesIO()
                ct.render(ct.prepare(self.src, mode), buf, size)
                img = Image.open(io.BytesIO(buf.getvalue()))
                self.assertEqual((img.format, img.size), ("GIF", (size, size)), (mode, size))

    def test_invalid_size_and_mode(self):
        flat = ct.prepare(self.src)
        for size in (0, -1, 2.5, True):
            with self.subTest(size=size), self.assertRaises(ValueError):
                ct.render(flat, io.BytesIO(), size)
        with self.assertRaises(ValueError):
            ct.prepare(self.src, "bogus")

    def run_main(self, *args):
        with mock.patch.object(sys, "argv", ["convert_tiles.py", *args]), \
                mock.patch("builtins.print"), mock.patch("sys.stderr"):
            return ct.main()

    def test_exit_status(self):
        out = os.path.join(self.dir, "out")
        self.assertEqual(self.run_main("--input", self.dir, "--output", out, "--size", "16"), 0)
        self.assertEqual(os.listdir(out), ["zz_logo16.gif"])
        with open(os.path.join(self.dir, "bad.webp"), "wb") as f:
            f.write(b"not an image")
        self.assertEqual(self.run_main("--input", self.dir, "--output", out), 1)

    def test_empty_input(self):
        empty = tempfile.mkdtemp()
        self.assertEqual(self.run_main("--input", empty), 1)
        self.assertEqual(self.run_main("--input", empty, "--allow-empty"), 0)


class Erode(unittest.TestCase):
    def test_matches_pil_min_filter(self):
        rng = np.random.default_rng(0)
        for k in (3, 15, 19):
            a = rng.integers(0, 256, size=(67, 53), dtype=np.uint8)
            expected = np.array(Image.fromarray(a).filter(ImageFilter.MinFilter(k)))
            np.testing.assert_array_equal(ct.erode(a, k), expected, err_msg=f"k={k}")


if __name__ == "__main__":
    unittest.main()


class AlphaAwareCrop(unittest.TestCase):
    def _save(self, img):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: [os.remove(os.path.join(d, f)) for f in os.listdir(d)] and os.rmdir(d))
        p = os.path.join(d, "x.webp")
        img.save(p, lossless=True)
        return p

    def test_white_logo_part_on_transparency_is_content(self):
        img = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
        img.paste((200, 0, 0, 255), (20, 20, 50, 80))   # red block
        img.paste((255, 255, 255, 255), (50, 20, 80, 80))  # white block, part of the logo
        p = self._save(img)
        self.assertEqual(ct.prepare(p, "tight").size, (61, 61))                      # both blocks
        self.assertEqual(ct.prepare(p, "tight", alpha_aware=False).size, (31, 61))   # old rule drops white

    def test_logo_on_solid_white_still_trims_white(self):
        img = Image.new("RGBA", (100, 100), (255, 255, 255, 255))
        img.paste((0, 0, 200, 255), (30, 30, 60, 70))
        self.assertEqual(ct.prepare(self._save(img), "tight").size, (31, 41))

    def test_has_transparent_background(self):
        a = np.zeros((10, 10), np.uint8)
        self.assertTrue(ct.has_transparent_background(a))
        self.assertFalse(ct.has_transparent_background(np.full((10, 10), 255, np.uint8)))
        a = np.full((10, 10), 255, np.uint8)
        a[4:6, 4:6] = 0  # a transparent hole in the middle is not a background
        self.assertFalse(ct.has_transparent_background(a))
