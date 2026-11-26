#!/usr/bin/env python3
"""Tests of make_system_image.py (plan 01-15) on a synthetic tree: one fitting image, one that must be refused.

  python3 -m unittest discover -s spikes/06-wakeword/scripts -p 'test_make_system_image.py'

They need the littlefs module (see make_system_image.load_littlefs) and skip without it.
"""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_system_image as msi  # noqa: E402

try:
    msi.load_littlefs()
    HAVE_LITTLEFS = True
except msi.Refused:
    HAVE_LITTLEFS = False


def fake_inputs(root, base_bytes, model_bytes):
    base = root / "base"
    base.mkdir()
    (base / "a.bin").write_bytes(b"\x01" * base_bytes)
    (base / "small.txt").write_text("dropped by the tests\n", encoding="utf-8")
    esp_sr = root / "esp-sr"
    (esp_sr).mkdir()
    (esp_sr / "idf_component.yml").write_text("version: 2.6.1\n", encoding="utf-8")
    for name in msi.MODELS:
        model = esp_sr / "model/wakenet_model" / name
        model.mkdir(parents=True)
        (model / "wn10_data_p2").write_bytes(b"\x02" * model_bytes)
        (model / "_MODEL_INFO_p2").write_text("info\n", encoding="utf-8")
    return base, esp_sr


@unittest.skipUnless(HAVE_LITTLEFS, "littlefs module not available")
class MakeSystemImage(unittest.TestCase):
    def run_main(self, base, esp_sr, *extra):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = msi.main(["--base-tree", str(base), "--esp-sr", str(esp_sr)] + list(extra))
        return code, out.getvalue(), err.getvalue()

    def test_models_that_fit_are_staged_in_the_esp_sr_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            base, esp_sr = fake_inputs(tmp, 100000, 100000)
            dest = tmp / "staged"
            msi.stage(base, esp_sr, dest, msi.MODELS)
            for name in msi.MODELS:
                self.assertEqual((dest / "srmodel" / name / "wn10_data").stat().st_size, 100000)
                self.assertTrue((dest / "srmodel" / name / "_MODEL_INFO_").is_file())
            self.assertTrue(msi.measure(dest)["fits"])

    def test_an_image_that_does_not_fit_is_refused_and_nothing_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            base, esp_sr = fake_inputs(tmp, 2000000, 600000)   # 2.0 MB + 2 x 0.6 MB > 3000K
            image = tmp / "system.bin"
            code, out, err = self.run_main(base, esp_sr, "--drop", "small.txt", "--out", str(image))
            self.assertEqual(code, 1, out + err)
            self.assertIn("does not fit", err)
            self.assertFalse(image.exists())


if __name__ == "__main__":
    unittest.main()
