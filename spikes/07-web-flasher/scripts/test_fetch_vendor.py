"""Tests for fetch_vendor.py: integrity first, no extraction, nothing unlisted. No network.

Run: python3 -m unittest discover -s spikes/07-web-flasher/scripts -p 'test_fetch_vendor.py'
"""
import hashlib
import io
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fetch_vendor as fv  # noqa: E402

NAME = "esp-web-tools-10.5.2.tgz"


def tarball(members):
    """members: list of (name, bytes | tarfile.TarInfo-kind) -> gz bytes."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, payload in members:
            info = tarfile.TarInfo(name)
            if isinstance(payload, tuple):  # (kind, linkname)
                info.type, info.linkname = payload
                archive.addfile(info)
            else:
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def sums_for(data, extra=None):
    files = {}
    for inner, content in fv.read_archive(data, NAME).items():
        files["esp-web-tools-10.5.2/" + inner] = hashlib.sha512(content).hexdigest()
    files.update(extra or {})
    return files


GOOD = [("package/LICENSE", b"licence"), ("package/package.json", b"{}"),
        ("package/dist/web/install-button.js", b"js"), ("package/dist/other.js", b"not kept")]


class Vendor(unittest.TestCase):
    def run_vendor(self, data, approved=None, files=None, only=NAME):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        approved = approved if approved is not None else {NAME: fv.integrity(data)}
        files = files if files is not None else sums_for(data)
        written = fv.vendor({only: data}, approved, files, tmp.name)
        return Path(tmp.name), written

    def test_keeps_only_the_listed_prefixes(self):
        out, written = self.run_vendor(tarball(GOOD))
        names = sorted(str(p.relative_to(out)) for p in written)
        self.assertEqual(names, ["vendor/esp-web-tools-10.5.2/LICENSE", "vendor/esp-web-tools-10.5.2/dist/web/install-button.js",
                                 "vendor/esp-web-tools-10.5.2/package.json"])

    def test_wrong_integrity_reads_nothing_and_writes_nothing(self):
        data = tarball(GOOD)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(fv.VendorError):
                fv.vendor({NAME: data}, {NAME: fv.integrity(data + b"x")}, sums_for(data), tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_a_tarball_outside_the_approved_set_is_refused(self):
        data = tarball(GOOD)
        with self.assertRaises(fv.VendorError):
            self.run_vendor(data, approved={"other-1.0.0.tgz": fv.integrity(data)})

    def test_path_traversal_and_absolute_names_are_refused(self):
        for name in ("package/../../escape.js", "/etc/passwd", "package/dist/web/../../../x"):
            with self.assertRaises(fv.VendorError, msg=name):
                self.run_vendor(tarball(GOOD + [(name, b"x")]), files={})

    def test_links_and_device_nodes_are_refused(self):
        for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE):
            with self.assertRaises(fv.VendorError, msg=str(kind)):
                self.run_vendor(tarball(GOOD + [("package/dist/web/link.js", (kind, "/etc/passwd"))]), files={})

    def test_a_kept_file_that_sha512sums_does_not_list_is_refused(self):
        data = tarball(GOOD + [("package/dist/web/added.js", b"new")])
        files = sums_for(tarball(GOOD))
        with self.assertRaises(fv.VendorError):
            self.run_vendor(data, files=files)

    def test_a_file_that_differs_from_its_sha512_is_refused_and_nothing_is_written(self):
        data = tarball(GOOD)
        files = sums_for(data)
        files["esp-web-tools-10.5.2/package.json"] = "0" * 128
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(fv.VendorError):
                fv.vendor({NAME: data}, {NAME: fv.integrity(data)}, files, tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_a_listed_file_missing_from_the_archive_is_refused(self):
        data = tarball(GOOD)
        files = sums_for(data, {"esp-web-tools-10.5.2/dist/web/gone.js": "1" * 128})
        with self.assertRaises(fv.VendorError):
            self.run_vendor(data, files=files)

    def test_not_a_tarball_is_refused(self):
        with self.assertRaises(fv.VendorError):
            fv.read_archive(b"not gzip", NAME)


class Recorded(unittest.TestCase):
    def test_the_committed_sums_carry_the_approved_integrity_and_only_https_registry_urls(self):
        listed, files = fv.read_sums()
        self.assertEqual(listed, fv.APPROVED)
        self.assertTrue(files and all(len(d) == 128 for d in files.values()))
        for name in fv.APPROVED:
            self.assertTrue(fv.tarball_url(name).startswith("https://registry.npmjs.org/"))

    def test_the_approved_strings_are_the_ones_in_packages_md(self):
        text = (HERE.parents[2] / "tools/host/PACKAGES.md").read_text(encoding="utf-8")
        for value in fv.APPROVED.values():
            self.assertIn(value, text)


if __name__ == "__main__":
    unittest.main()
