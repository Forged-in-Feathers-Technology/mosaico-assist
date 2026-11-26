"""Tests for serve_and_check.py: the check must be able to fail. No browser, loopback only.

Run: python3 -m unittest discover -s spikes/07-web-flasher/scripts -p 'test_serve_and_check.py'
The cases that need the real staged directory (.local/webflash, made by make_manifest.py and
fetch_vendor.py) skip when it is absent, as it is on CI.
"""
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import serve_and_check as sc  # noqa: E402

sys.path.insert(0, str(sc.REPO_ROOT / "tools" / "common"))
import local_paths  # noqa: E402

STAGED = Path(local_paths.local_dir()) / "webflash"


def running(directory):
    httpd = sc.make_server(directory, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def stop():
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    return "http://%s:%d" % (sc.LOOPBACK, httpd.server_address[1]), stop


class Refusals(unittest.TestCase):
    def test_only_the_loopback_address_is_checked(self):
        for base in ("http://example.org", "https://example.org:8443"):
            passes, bad = sc.check_remote(base, ".")
            self.assertEqual(passes, [])
            self.assertIn("loopback", bad[0])

    def test_the_server_listens_on_loopback_only(self):
        httpd = sc.make_server(tempfile.gettempdir(), 0)
        self.addCleanup(httpd.server_close)
        self.assertEqual(httpd.server_address[0], sc.LOOPBACK)

    def test_an_empty_directory_reports_every_missing_file_and_no_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "stage.json").write_text('{"parts": []}')
            base, stop = running(tmp)
            try:
                passes, bad = sc.check_remote(base, tmp)
            finally:
                stop()
        self.assertEqual([p for p in passes if p.startswith("part")], [])
        self.assertTrue(any("index.html could not be fetched" in b for b in bad), bad)
        self.assertTrue(any("manifest-update.json could not be fetched" in b for b in bad), bad)
        self.assertTrue(any("install-button.js" in b for b in bad), bad)


@unittest.skipUnless((STAGED / "stage.json").is_file() and (STAGED / "vendor").is_dir(),
                     "no staged directory under .local/webflash")
class AgainstTheStagedDirectory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.copy = Path(self.tmp.name) / "webflash"
        shutil.copytree(STAGED, self.copy)

    def check(self):
        base, stop = running(self.copy)
        try:
            return sc.check_remote(base, self.copy)
        finally:
            stop()

    def test_the_untouched_directory_passes(self):
        passes, bad = self.check()
        self.assertEqual(bad, [])
        self.assertGreaterEqual(len(passes), 8)

    def test_one_flipped_byte_in_a_part_is_a_difference(self):
        part = self.copy / "firmware" / "system.bin"
        data = bytearray(part.read_bytes())
        data[100] ^= 0xFF
        part.write_bytes(bytes(data))
        _passes, bad = self.check()
        self.assertTrue(any("system.bin" in b for b in bad), bad)

    def test_a_missing_part_is_a_difference(self):
        (self.copy / "firmware" / "ui_apps.bin").unlink()
        _passes, bad = self.check()
        self.assertTrue(any("ui_apps.bin could not be fetched" in b for b in bad), bad)

    def test_a_missing_vendor_chunk_is_a_difference(self):
        chunk = next((self.copy / "vendor/esp-web-tools-10.5.2/dist/web").glob("esp32s31-*.js"))
        chunk.unlink()
        _passes, bad = self.check()
        self.assertTrue(any(chunk.name in b for b in bad), bad)

    def test_an_edited_page_is_a_difference(self):
        (self.copy / "index.html").write_text("<html></html>")
        _passes, bad = self.check()
        self.assertTrue(any("index.html" in b for b in bad), bad)


if __name__ == "__main__":
    unittest.main()
