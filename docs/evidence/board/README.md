# Bench facts for the user's ESP-Mosaico board (plan 01-08)

Everything here was read from the board on 2026-11-25 through `tools/board/guard.py`
(identity from sysfs, then the vendor CLI's read-only `iris device-status --inventory`).
Nothing was written to the board. USB serial, MAC and device id are not recorded in tracked
files: they live in `.local/board.json` (mode 600, ignored by git). In this file the MAC
appears as `<mac>`. Hash values are the first 8 hex digits.

## Identity (observed on the board on 2026-11-25)

| item | value |
| --- | --- |
| USB identity in app mode | vendor `303a`, product `4002`, product string `ESP-Iris Mosaico Claw` |
| by-id nodes | `usb-Espressif_ESP-Iris_Mosaico_Claw_<mac>-if00` (Iris console) and `...-if02` (Iris data) |
| USB serial equals the hardware MAC | yes (12 hex digits, same value in `hardware_mac` of the device status) |
| other ESP devices on the bus | three `303a:1001` USB Serial/JTAG units, one `1a86:7523` and one `1a86:55d3` serial adapter; none was opened, reset or probed |
| by-id list before and after the status reads | identical |

The vendor CLI's `iris list` is passive: it listed every serial endpoint (including the other
boards) as `state: discovered` with no ownership and opened none of them. Automatic admission
only considers Iris descriptors (`303a:4002`), and the ROM and USB Serial/JTAG ids are refused
by `iris_usb_allowed`. The status reads opened the board's own two Iris CDC interfaces and nothing else.

## Live status (read-only, `guard.py iris-status`)

| field | value | note |
| --- | --- | --- |
| `firmware_mode` | `normal` | the guard's `leave-vibe` waits for `application`, which this firmware never reports (see below) |
| firmware (`project_name`, `app_version`) | `Mosaico-Claw` 0.8.0 | the factory Mosaico Claw application; the fork's upstream pin is 0.8.1 |
| `mode` | `develop` | |
| `chip_target`, `board_id` | `esp32s31`, `esp-mosaico` | |
| `product_contract` | `esp-mosaico/v2` | |
| `layout_id` | `mosaico-retained-test-2m-v2` | equals the layout research Pattern 3 assumed |
| `layout_version` | 5 | |
| partition table sha256 (live inventory) | `637a8e4a...` | the 4 KiB table sector as the vendor hashes it |
| bootloader sha256 (live inventory) | `46ebaa95...` | |
| running app ELF sha256 (`firmware_sha256`) | `ce9f5d16...` | |
| `recovery_abi` | 2 | the only recovery field the normal-mode status carries |
| Iris transport | USB, `transport` 1, `link_count` 2 (control on `-if00`, data on `-if02`) | |
| `crash_count`, `crash_loop_triggered` | 0, false | |

### Vibe Mode (recovery) version: not observable here

The plan asked for the Vibe Mode version from the vendor status. In normal mode the status has
no recovery version field; the vendor reads it as `app_version` only while the board runs
Vibe Mode itself, and entering Vibe Mode was not approved for this plan. So the version is **not
known**. What the live status does show is consistent with a Vibe Mode that speaks the current
contract: `layout_id` ends in `-v2`, `layout_version` is 5 and `recovery_abi` is 2. Whether it is
0.2.0 or newer (the minimum for System Update) is still open and is settled the first time the
board is in Vibe Mode (a later plan) or by decoding the app descriptor of the dump's `vibe_mode`
partition with a tool that reads that one header only.
