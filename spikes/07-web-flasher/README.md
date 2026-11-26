# Spike S7: ESP Web Tools update page for the ESP-Mosaico (plan 01-25)

Host-side preparation of the browser flasher. Nothing here touches a board. The device
flash and the Vibe Mode entry check afterwards are plan 01-17; only a human at the browser
can run them (WebSerial needs a click and a port chooser).

Scope is decision D-15: the UPDATE (coexist) manifest only. There is no blank-board
bootstrap manifest and none must be added here.

## What the manifest writes

| offset | part (from `flasher_args.json`) | region |
| --- | --- | --- |
| `0x210000` | `Mosaico-Claw.bin` | `main_app` |
| `0x9e0000` | `ui_apps.bin` | `ui_apps` |
| `0xd00000` | `system.bin` | `system` |

The bootloader (`0x2000`), the partition table (`0x8000`) and otadata (`0x9000`) are in
`flasher_args.json` and are deliberately left out. `make_manifest.py` refuses any part in
`vibe_mode`, `sysmeta`, `nvs`, a gap or at offset 0, any part that does not start at its
region, and a missing part. It then passes the manifest through
`tools/board/policy.py:check_web_manifest`, which also refuses any erase key and a manifest
that would erase silently. `chipFamily` is `ESP32-S31`, there is no `serialType`, and part
paths are relative.

The manifest keys that matter for erasing are `"new_install_prompt_erase": true` and
`"new_install_improv_wait_time": 0`. The plan text said to leave `new_install_prompt_erase`
absent. That would be the dangerous choice, see the next section.

## Can any dialog path erase the chip? Yes, two; both are closed here

Read from the vendored esp-web-tools 10.5.2 sources (`dist/install-dialog.js`,
`dist/flash.js`, `dist/util/manifest.js`) and esptool-js 0.7.1 (`lib/esploader.js`):

* The only whole-chip erase is `flash.js`: `if (eraseFirst) { await esploader.eraseFlash(); }`,
  which sends the ROM/stub chip-erase command. It would remove Vibe Mode at `0x20000`.
  `writeFlash` is called with `eraseAll: false`, and esptool-js only erases inside the
  sectors of each image it writes (flash begin), never the rest of the chip.
* `eraseFirst` is true through three UI routes:
  1. **Device without Improv, `new_install_prompt_erase` absent:** the dashboard calls
     `_startInstall(true)`. The chip is erased with no question. This is the Observore
     lesson, now confirmed for 10.5.2 from the source. It is why the key is `true` here.
  2. **`new_install_prompt_erase` true:** an "Erase device" checkbox is shown. It starts
     unticked; ticking it then pressing Next erases the chip. **This path is still open in
     the library.**
  3. **"Erase User Data" button:** shown only when the device answers the Improv probe with
     the same firmware name and version as the manifest. `"new_install_improv_wait_time": 0`
     skips the probe (`_client = null`), so the button cannot appear.
* `new_install_skip_erase` is deprecated in 10.5.2 and is converted to
  `new_install_prompt_erase = true` in `dist/util/manifest.js`, so the policy's acceptance of
  either key is correct for this version. (The comment in `policy.py` that says the reading was
  "not re-verified against esp-web-tools 10.5.2" can now be updated: it is verified.)

Hazard for plan 01-17: **path 2 is a single tick away.** The page therefore loads
`guard.js` before the installer. The installer assigns the esptool-js loader to
`window.esploader` before using it; the guard intercepts that assignment and gives the object
a read-only own `eraseFlash` that rejects. A ticked box then ends in an error dialog before
anything is written. This is defence in depth: it is tested under node (`test_manifest.py`,
class `EraseGuard`) but has NOT been exercised in a browser against a board. The human
instruction stays: **do not tick "Erase device", never use any erase button.** If a dialog ever
shows "Erasing device", unplug and stop.

## Does esptool-js 0.7.1 know the ESP32-S31?

Yes, in source. `lib/targets/esp32s31.js` defines `CHIP_NAME = "ESP32-S31"`,
`IMAGE_CHIP_ID = 32`, `USES_MAGIC_VALUE = false` (the chip is recognised by the chip id from
GET_SECURITY_INFO) and `BOOTLOADER_FLASH_OFFSET = 0x2000`; the S31 flasher stub is inside the
installer bundle (`dist/web/esp32s31-*.js`). The installer picks the build with
`b.chipFamily === esploader.chip.CHIP_NAME` at runtime, so the JSON value `ESP32-S31` matches
even though the TypeScript type of the manifest does not list it. Nothing is type-checked on
a JSON manifest. This is source evidence only: detection, the stub and the USB-OTG ROM serial
path on a real S31 are exactly what plan 01-17 tests. If detection fails, record the exact
dialog text and the browser console and do not try anything else on the board.

Two behaviours worth knowing: `flash.js` uses `flashSize/flashMode/flashFreq: "keep"`, and
esptool-js only rewrites an image header at the bootloader offset, which this manifest does
not write, so the three images go out byte for byte. The ROM USB id (`0x0020`) is not in the
installer's CDC list, so the port counts as `uart` and the build without `serialType` is
chosen.

## Versions

`npm view esp-web-tools` on 2026-11-24 returned 10.5.2 as `latest` (published 2026-11-12) and
no 10.5.3 exists, so the 10.5.3 mentioned in the research SUMMARY and the STACK file is
resolved to **10.5.2**. esptool-js is **0.7.1**.

## Vendored installer (files are not tracked)

`tools/ci/check_scrub.py` reads everything under `spikes/` and the minified installer and its
embedded stub data trip its long-secret, hostname and url-host rules. Loosening a rule for
third-party minified code is not acceptable, so the repository tracks only the hashes
(`vendor/SHA512SUMS`) and the script that rebuilds the files:

    python3 spikes/07-web-flasher/scripts/fetch_vendor.py --out "$(python3 tools/common/local_paths.py)/webflash"

It downloads the two npm tarballs from the registry (https, those two URLs only), compares each
with the `dist.integrity` approved in plan 01-04 before reading a member, copies the 33
listed files out of the archive in memory (no tar extraction, so no member name or link can
write elsewhere), checks every file against its sha512 and refuses an archive that holds an
unlisted file in a kept directory. No `npm install`, no install script, no `npx`, nothing global.
The installer bundle (`dist/web`) embeds its dependencies; the unminified `dist/flash.js`,
`dist/install-dialog.js` and esptool-js `lib/esploader.js` are kept only so the erase analysis
above can be re-read.

## Build the served directory, then check it

    python3 spikes/07-web-flasher/scripts/make_manifest.py \
        --flasher-args docs/evidence/build/flasher_args.json \
        --build-dir .local/build/memprobe-a/src/build-ci \
        --out spikes/07-web-flasher/manifest-update.json \
        --stage-dir "$(python3 tools/common/local_paths.py)/webflash"
    python3 spikes/07-web-flasher/scripts/fetch_vendor.py --out "$(python3 tools/common/local_paths.py)/webflash"
    python3 spikes/07-web-flasher/scripts/serve_and_check.py \
        --dir "$(python3 tools/common/local_paths.py)/webflash" --port 8931 --check

`--check` starts the server on the loopback address, fetches the page, the guard, the manifest,
every part and every vendored file over HTTP with a cache-busting query, and prints `PASS` only
if: each part's served sha256 equals the file on disk, `stage.json` and the build's own
`build-manifest.json`; offsets equal `flasher_args.json`; the served manifest passes the policy
with the sizes of the bytes that came over the wire; the served page and guard are the tracked
files; every vendored file equals `vendor/SHA512SUMS`; the installer registers
`esp-web-install-button`; and the S31 chip name is in the served bundle. Otherwise it prints each
`DIFFERENCE`. Stopping the server is part of the check.

## For the human run (plan 01-17)

1. Serve: `serve_and_check.py --dir .../webflash --port 8931` (no `--check`). It listens on
   127.0.0.1 only; there is no option to listen elsewhere.
2. Browser: Vivaldi, or Brave with its Web Serial flag turned on (search for "serial" in the
   browser's flags page). Open the page as `127.0.0.1:8931` (WebSerial needs localhost or HTTPS).
3. ROM mode: power the board off, hold BOOT, press POWER (the sequence the vendor's own
   flasher gives). The port is the onboard Type-C.
4. Click the button, choose the port. Expect the dialog "Initialized. Found ESP32-S31" and
   then a confirmation naming `mosaico-assist update` version 0.8.1. **If a dialog offers
   "Erase device", leave it unticked.**
5. Success: "Installation complete!". Failure looks like "Your ESP32-S31 board is not
   supported" (the chip name did not match the manifest), "Failed to initialize" (ROM mode or
   detection), "Downloading firmware ... failed" (a part is missing from the served directory)
   or a write error. Paste the exact text and the console log.
6. Afterwards run the Vibe Mode entry check (D-15) and the partition-table check, then stop
   the server (Ctrl-C).

## Limits, stated plainly

* Nothing here ran in a browser or on a board. `serve_and_check.py` proves the served bytes;
  it cannot prove that WebSerial, esptool-js or the S31 stub work.
* The parts are those of the `memprobe-a` build of plan 01-09 (version 0.8.1). A newer build
  needs `make_manifest.py` re-run; `flasher_args.json` offsets are identical.
* `guard.js` is defence in depth, not a safety property of the library.

## Result of the human run (plan 01-17, 2026-11-26)

The user flashed from this page. The chip was detected and the three parts were written; the system part took 20.099 s
(3,072,000 bytes, 1,192,184 compressed). After "Hard resetting via RTS pin" the port was lost, the page stayed at "Wrapping up" and the
board needed a power cycle before it enumerated again; then the normal UI came up. Vibe Mode 0.4.1 opened by the AI button and by
software, and the partition table hash was unchanged. Decision: GO-WITH-FALLBACK, see `DECISION.md`; console text in
`fixtures/console-tail.txt`; Vibe Mode evidence in `docs/evidence/vibe-mode/README.md`. Not captured: total flash time, the hash
lines of the first two parts, the browser's name.
