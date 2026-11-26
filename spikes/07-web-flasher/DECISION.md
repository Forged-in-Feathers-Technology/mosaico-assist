---
spike: 07-web-flasher
requirement: FND-04
status: GO-WITH-FALLBACK
decided: 2026-11-26
reason: flash works and Vibe Mode survives, but the post-flash reset hung the page and the board needed a manual power cycle
fallback: esptool command plus Iris system-update instructions
blocking: none
affects_phases: [5]
versions: {esp_web_tools: 10.5.2, esptool_js: 0.7.1, fw: 86e395a, app: 0.8.1, vibe_mode: 0.4.1}
numbers:
  system_part_write_s: 20.099
  system_part_bytes_written_bytes: 3072000
  system_part_compressed_bytes: 1192184
  part_count: 3
  chip_detected_count: 1
  manual_power_cycles_count: 1
reference_only: {}
evidence:
  - spikes/07-web-flasher/fixtures/console-tail.txt
  - spikes/07-web-flasher/README.md
  - docs/evidence/vibe-mode/README.md
what_would_change_this: a Phase 5 re-run where the board re-enumerates and the page reaches "Installation complete!" without a power cycle, which would make the browser flasher the primary route (GO)
---

## What was measured

FND-04 web-flasher item and the browser half of FND-03: whether ESP Web Tools 10.5.2 (esptool-js 0.7.1) can update a
Mosaico over WebSerial with the parts-only manifest of this spike, and whether Vibe Mode survives it.

## How

The user served the vendored page from the loopback address (README, "For the human run"), entered ROM mode with BOOT plus
POWER (the software `enter-rom` was not used), clicked the button and chose the onboard Type-C port. The manifest wrote the three
parts of the 0.8.1 `memprobe-a` build: `main_app` 0x210000, `ui_apps` 0x9e0000, `system` 0xd00000, with
`new_install_prompt_erase` true and Improv wait 0. The browser was Chromium based; the user did not name it. Afterwards the
board was read through the guard (read-only) and Vibe Mode was entered by both routes.

## Result

* Chip detection worked: the S31 was recognised and the three parts were written (chip detected 1, part count 3). The system part
  went out as 3,072,000 bytes (1,192,184 compressed) in 20.099 s. The total time and the "Hash of data verified" lines of the
  first two parts were not captured and are not claimed.
* The end was not clean. After "Hard resetting via RTS pin" the console showed "The device has been lost" and a NetworkError when
  the page tried to reopen the port; the page stayed at "Wrapping up", never at "Installation complete!". The board did not
  enumerate on USB until the user power-cycled it (once). It then showed the normal UI.
* Afterwards: `iris-status` reports `Mosaico-Claw` 0.8.1, `normal`, `crash_count` 0, `reset_reason` 1; the partition table hash
  (`637a8e4a`) is unchanged. Vibe Mode 0.4.1 opened by the AI button plus Reset and by software (`enter-vibe` gives `recovery`,
  `leave-vibe` gives `normal`). The erase box was not ticked per the user's instructions (not separately stated); a whole-chip
  erase would have removed Vibe Mode, so the surviving Vibe Mode is the evidence that none ran. `guard.js` was loaded but never
  triggered, so it is still untested in a browser.

## Decision

GO-WITH-FALLBACK. The flash path works and keeps the retained layout, but a user who does not know to unplug the board would see a
stuck page and a dead device, so it cannot be the only documented install route. Fallback: the esptool command plus Iris
system-update instructions (the vendor `.irisfw` flow).

Phase 5 (REL-01) must: publish the parts-only manifest only (bootloader 0x2000, partition table 0x8000 and otadata 0x9000 stay
excluded); tell the user to leave "Erase device" unticked and never use an erase button, because the library still offers that
checkbox when `new_install_prompt_erase` is true and the manifest cannot remove it; test `guard.js` in a browser against a board
before relying on it; investigate the stuck "Wrapping up" (probably the RTS hard reset drops the USB port and the page cannot reopen it; not established) and either document the manual power cycle on the page or find a reset that re-enumerates; and measure the total
flash time and capture the per-part hash lines. Not blocking: the board recovered and Vibe Mode was never lost.
