#!/usr/bin/env python3
"""Serve the web flasher page on 127.0.0.1 and prove the SERVED bytes are the built artifacts.

A flasher once shipped with every check green while the page was 100% broken, because the
checks read the generator's inputs and never fetched what a browser fetches. This script
fetches the page, the guard, the manifest, every flash part and every vendored installer file
over HTTP (cache-busting query on each request) and compares:

  * sha256 of each part as served == the file in the served directory == stage.json (written by
    make_manifest.py) == the sha256 in the build's own build-manifest.json when it was found
  * part offsets in the served manifest == offsets of flasher_args.json (matched by file name)
  * the served manifest passes tools/board/policy.check_web_manifest with the sizes of the
    bytes that came over the wire, and equals the tracked manifest-update.json
  * served index.html, guard.js are the tracked files; guard.js is loaded before the installer;
    the page loads the vendored installer that exists
  * every vendored file == its sha512 in vendor/SHA512SUMS; the installer registers
    esp-web-install-button, and the S31 chip name is in the served bundle

    serve_and_check.py --dir DIR [--port N] --check    serve, check, stop, exit 0 only on PASS
    serve_and_check.py --dir DIR [--port N]            serve until Ctrl-C (127.0.0.1 only)

There is no option to listen on another address: WebSerial needs localhost or HTTPS, and the
page must not be reachable from the network while a board is attached.
"""
from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPIKE = HERE.parent
REPO_ROOT = HERE.parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools" / "board"))
sys.path.insert(0, str(HERE))

import fetch_vendor  # noqa: E402
import policy  # noqa: E402

LOOPBACK = "127.0.0.1"
INSTALLER = "vendor/esp-web-tools-10.5.2/dist/web/install-button.js"
DEFAULT_FLASHER_ARGS = REPO_ROOT / "docs/evidence/build/flasher_args.json"
TYPES = {".js": "text/javascript", ".json": "application/json", ".html": "text/html",
         ".bin": "application/octet-stream", ".css": "text/css"}


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, **TYPES, "": "application/octet-stream"}

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt, *args):  # one line per request on stderr is noise in a check run
        pass


def make_server(directory, port):
    handler = lambda *a, **kw: Handler(*a, directory=str(directory), **kw)  # noqa: E731
    return http.server.ThreadingHTTPServer((LOOPBACK, port), handler)


# --------------------------------------------------------------------------- the check

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy


def get(base, path):
    """(bytes, content-type) of base/path with a cache-busting query; raises OSError on failure."""
    url = "%s/%s?cb=%d" % (base.rstrip("/"), urllib.parse.quote(path), time.time_ns())
    with _opener.open(urllib.request.Request(url), timeout=15) as response:
        return response.read(), response.headers.get_content_type()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def check_remote(base, directory, flasher_args_path=DEFAULT_FLASHER_ARGS, layout=None):
    """Fetch everything over HTTP from `base` and compare. Returns (passes, differences)."""
    name = urllib.parse.urlsplit(base).hostname
    if name not in ("127.0.0.1", "localhost", "::1"):
        return [], ["refusing to check %s: this tool only talks to the loopback address" % base]
    directory = Path(directory)
    passes, bad = [], []
    layout = layout or policy.load_layout()

    def fetch(path, want_type=None):
        try:
            data, ctype = get(base, path)
        except (OSError, urllib.error.URLError) as err:
            if isinstance(err, urllib.error.HTTPError):
                err.close()
            bad.append("%s could not be fetched: %s" % (path, err))
            return None
        if want_type and ctype != want_type:
            bad.append("%s is served as %s, a browser needs %s" % (path, ctype, want_type))
        return data

    def same(path, data, expected, label):
        if data is not None and data != expected:
            bad.append("%s served (sha256 %s) differs from %s (sha256 %s)"
                       % (path, sha256(data)[:16], label, sha256(expected)[:16]))
            return False
        return data is not None

    # -- page and guard: served == tracked source == staged copy
    page = fetch("index.html", "text/html")
    guard = fetch("guard.js", "text/javascript")
    for name, data in (("index.html", page), ("guard.js", guard)):
        tracked = (SPIKE / name).read_bytes()
        if same(name, data, tracked, "the tracked file") and same(name, data, (directory / name).read_bytes(),
                                                                    "the staged file"):
            passes.append("page file %s identical to the tracked source (sha256 %s)" % (name, sha256(data)[:16]))
    if page is not None:
        text = page.decode("utf-8", "replace")
        if INSTALLER not in text or 'manifest="manifest-update.json"' not in text:
            bad.append("index.html does not load %s with manifest-update.json" % INSTALLER)
        elif text.find('src="guard.js"') < 0 or text.find('src="guard.js"') > text.find(INSTALLER):
            bad.append("index.html does not load guard.js before the installer")
        else:
            passes.append("index.html loads guard.js, then the vendored installer")

    # -- manifest: served == tracked, passes the policy with the sizes that came over the wire
    raw = fetch("manifest-update.json", "application/json")
    served_parts = {}
    if raw is not None:
        same("manifest-update.json", raw, (SPIKE / "manifest-update.json").read_bytes(), "the tracked manifest")
        try:
            manifest = policy.loads_strict(raw.decode("utf-8"))
            flasher_args = policy.loads_strict(Path(flasher_args_path).read_text(encoding="utf-8"))
        except (ValueError, OSError, policy.Refusal) as err:
            bad.append("manifest or flasher_args.json is not strict JSON: %s" % err)
            manifest = flasher_args = None
        if manifest is not None:
            stage = json.loads((directory / "stage.json").read_text(encoding="utf-8"))
            recorded = {e["path"]: e for e in stage["parts"]}
            for build in manifest.get("builds", []):
                for part in build.get("parts", []):
                    data = fetch(part["path"], "application/octet-stream")
                    if data is None:
                        continue
                    served_parts[part["path"]] = data
                    entry = recorded.get(part["path"])
                    if entry is None:
                        bad.append("%s is in the manifest but not in stage.json" % part["path"])
                        continue
                    local = (directory / part["path"]).read_bytes()
                    ok = same(part["path"], data, local, "the file in the served directory")
                    if sha256(data) != entry["sha256"]:
                        bad.append("%s served sha256 %s differs from stage.json %s"
                                   % (part["path"], sha256(data)[:16], entry["sha256"][:16]))
                        ok = False
                    if entry.get("build_record_sha256") not in (None, sha256(data)):
                        bad.append("%s differs from the sha256 in the build's own record" % part["path"])
                        ok = False
                    built = {int(o, 0): Path(p).name for o, p in flasher_args["flash_files"].items()}
                    if built.get(part["offset"]) != Path(part["path"]).name:
                        bad.append("%s at 0x%x does not match flasher_args.json" % (part["path"], part["offset"]))
                        ok = False
                    if ok:
                        passes.append("part %s at 0x%x: %d bytes, sha256 %s (served = local = stage.json%s)" % (
                            part["path"], part["offset"], len(data), sha256(data)[:16],
                            " = build record" if entry.get("build_record_sha256") else ""))
            try:
                policy.check_web_manifest(manifest, flasher_args, {p: len(d) for p, d in served_parts.items()}, layout)
                passes.append("served manifest passes policy.check_web_manifest (chipFamily %s, %d parts, no erase)"
                              % (policy.CHIP_NAME, len(served_parts)))
            except policy.Refusal as err:
                bad.append("served manifest refused by the policy: %s" % err)

    # -- vendored installer: every file in SHA512SUMS served and identical
    _, files = fetch_vendor.read_sums()
    count = 0
    served = {}
    for key, digest in sorted(files.items()):
        data = fetch("vendor/" + key, "text/javascript" if key.endswith(".js") else None)
        if data is None:
            continue
        served[key] = data
        if hashlib.sha512(data).hexdigest() != digest:
            bad.append("vendor/%s served bytes differ from vendor/SHA512SUMS" % key)
        else:
            count += 1
    if count == len(files):
        passes.append("vendor: %d files served and identical to vendor/SHA512SUMS" % count)
    button = served.get("esp-web-tools-10.5.2/dist/web/install-button.js", b"")
    if b'customElements.define("esp-web-install-button"' not in button:
        bad.append("the served installer does not register esp-web-install-button (the page would show every slot)")
    else:
        passes.append("served installer registers esp-web-install-button")
    bundle = b"".join(data for key, data in served.items()
                      if key.startswith("esp-web-tools-10.5.2/dist/web/install-dialog-"))
    if b'"ESP32-S31"' not in bundle or \
            b'CHIP_NAME = "ESP32-S31"' not in served.get("esptool-js-0.7.1/lib/targets/esp32s31.js", b""):
        bad.append("the S31 chip name is missing from the served installer bundle or esptool-js target")
    else:
        passes.append("served bundle and esptool-js target carry CHIP_NAME ESP32-S31")
    return passes, bad


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dir", required=True, type=Path, help="the staged directory (.local/webflash)")
    parser.add_argument("--port", type=int, default=8931)
    parser.add_argument("--check", action="store_true", help="serve, fetch and compare, then stop")
    parser.add_argument("--flasher-args", type=Path, default=DEFAULT_FLASHER_ARGS)
    args = parser.parse_args(argv)
    if not (args.dir / "manifest-update.json").is_file() or not (args.dir / "stage.json").is_file():
        print("FAIL: %s is not a staged directory (run make_manifest.py --stage-dir and fetch_vendor.py --out)" % args.dir)
        return 2
    httpd = make_server(args.dir, args.port)
    base = "http://%s:%d" % (LOOPBACK, httpd.server_address[1])
    if not args.check:
        print("serving %s at %s/  (loopback only, Ctrl-C to stop)" % (args.dir, base))
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
        return 0
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        passes, bad = check_remote(base, args.dir, args.flasher_args)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    for line in passes:
        print("PASS %s" % line)
    for line in bad:
        print("DIFFERENCE %s" % line)
    if bad:
        print("FAIL: %d difference(s)" % len(bad))
        return 1
    print("PASS (%d checks over HTTP on %s, server stopped)" % (len(passes), base))
    return 0


if __name__ == "__main__":
    sys.exit(main())
