# spikes/_template: the Iris-enabled skeleton every device spike starts from

A device spike is a standalone ESP-IDF app under `spikes/` (D-12). It is built from this
directory, never as part of the product, and it is written to the board's `main_app` partition
only, through `tools/board/guard.py`. The bootloader, the partition table, `otadata`, `nvs`,
`sysmeta` and `vibe_mode` are never written for a spike.

## Why Iris is not optional

The board has one connector, USB High-Speed, and ESP-Iris owns it: the application log, the
status, the software entry to Vibe Mode and the crash-loop recovery all go through Iris. A
spike without Iris has no readable log, no `guard.py enter-vibe`, and no crash counting, so it
could only be recovered by hardware. The template therefore copies the product's Iris
configuration exactly (role 1, contract `esp-mosaico/v2`, board `esp-mosaico`, layout
`mosaico-retained-test-2m-v2`, recovery ABI 2, state in the `sysmeta` partition, USB transport,
TCP off, QIO flash) and starts Iris first. `esp_mosaico_app_recovery` refuses to configure when
that contract is not met. Only the USB product string differs (`ESP-Iris Mosaico Spike`), so a
spike is recognisable in `lsusb` and in the by-id names.

## What is here

| Path | Role |
| --- | --- |
| `CMakeLists.txt`, `sdkconfig.defaults` | the project: retained partition CSV from the repository root (absolute path written at configure time), the product's Iris block, PSRAM and Wi-Fi memory settings, the SPI2 IDF patch applied like the product does |
| `main/` | `main.c` is the template app; `idf_component.yml` pins the two registry components Iris needs for USB to the versions of the product's `dependencies.lock` |
| `components/spike_base/` | `spike_base.c` (Iris start, healthy rule, Wi-Fi from NVS, provisioning listener, memory marks) and `spike_prov.c` (the parts without any ESP-IDF header: bounded line reader, strict JSON subset parser, constant-time nonce check, nonce generator) |
| `host/` | host tests of `spike_prov.c` with hostile input (`python3 -m unittest discover -s spikes/_template/host`), run by CI |
| `tools/package_spike_irisfw.py` | packs a spike build as an application-only System Update bundle |

To start a spike, copy `spikes/_template` to `spikes/NN-name/`, rename the project in
`CMakeLists.txt`, replace the body of `app_main` after `spike_base_start()`, and add the
components the spike needs to `main/idf_component.yml`. The copy keeps the relative path to the
repository root (`../..`).

## The calls

- `spike_base_start(name)`: boot probe (counts an early crash toward Iris crash-loop recovery),
  `nvs_flash_init` on the existing `nvs` partition (never erased; if it cannot be opened the spike
  carries on without it), `iris_ota_support_start()`, two seconds for USB, then `spike_mark_healthy()`
  and the first memory marks.
- `spike_mark_healthy()`: the rule of `main/app_recovery.c`. Blank otadata means a native first install
  and nothing to confirm; otherwise `esp_iris_mark_healthy()` accepts the pending image.
- `spike_mark(label)`: a `MAMEM` line labelled `<name>.<label>`, read by `tools/ci/parse_mem.py`.
- `spike_log_step(step, fmt, ...)`: a log line `SPIKE <name> <step> ...`. Never pass a secret.
- `spike_wifi_start()`: station mode from NVS namespace `app` (the keys the product's settings use).
  The values go straight into the driver config and are wiped; only the RSSI and the fact of the
  connection are logged (the address is not). The driver's own `wifi` log tag is lowered to warnings because
  it prints the network name at info level. The driver is told to keep its settings in RAM, and the
  Wi-Fi and PHY NVS storage options are off in `sdkconfig.defaults`, so the spike writes nothing to `nvs`.
- `spike_wait_config(&cfg)`: the one-shot provisioning exchange (D-08), below.

## The provisioning exchange

Nothing about the test home reaches the device through the image. After Wi-Fi is up, a spike calls
`spike_wait_config()`:

1. The device prints a random 6-digit nonce on its console (`SPIKE <name> nonce NNNNNN ...`, repeated
   every 20 s) and listens on TCP port 7777 for at most `CONFIG_SPIKE_PROV_WINDOW_S` seconds (120 by default).
2. The host connects, sends ONE line of JSON ended by a newline (at most 8192 bytes), and reads `OK` or `ERR`.
   The line has a required string `nonce` and optional strings `url_http`, `url_https`, `token`, `ca_pem`,
   `helper_name` and an optional boolean `allow_call`. Unknown or repeated keys, other types and strings
   that do not fit their field (192, 192, 512, 4096 and 64 bytes including the NUL) are refused, never cut.
3. The nonce is compared in constant time. Every refusal answers `ERR`, with no hint of the reason, and leaves
   the result struct all zero.
4. At most three connections are served, one at a time, 10 s each; then the listener is closed for good. A second
   call to `spike_wait_config()` in the same boot returns `ESP_ERR_INVALID_STATE` (reboot to arm it again).
5. The line buffer is zeroed on every path. The values live only in the caller's `spike_config_t` (RAM). The log
   says which fields arrived, never what they hold.

The device does not log its address; the host takes it from the router's client list or its own neighbour table.
The host side keeps the values out of process arguments and logs (plan 01-13 owns that client). To see the exchange
with made-up values only, send one line with `nc` while reading the nonce from the log; never type a real token this way.

## Build

```
tools/host/docker_build.sh LABEL --project spikes/_template
```

The build runs from a fresh clone of `HEAD` in the digest-pinned container at `/work`, one build at a time. Commit
first: uncommitted changes are not in the build. The product's `dependencies.lock` is not touched (the standalone
project resolves its own, in the clone). The image is `.local/build/LABEL/spike_template.bin`; the flashed offset in
`flasher_args.json` must be `0x210000` and nothing else of the build is ever written.

## Install (main_app only, no ROM mode)

1. Pack: `python3 spikes/_template/tools/package_spike_irisfw.py --build-dir .local/build/LABEL/src/build-ci --output .local/build/LABEL/spike.irisfw`
2. Check offline: `python3 tools/board/guard.py check-manifest .local/build/LABEL/spike.irisfw` must say
   `bundle manifest accepted` (it refuses anything outside `main_app`).
3. Install: `python3 tools/board/guard.py iris-update --bundle .local/build/LABEL/spike.irisfw`.

The bundle carries only the partition table (identical to the board's, so the vendor skips that write) and the
application. `ui_apps` and `system` are not erased or rewritten.

The fallback is ROM mode: `guard.py enter-rom`, then `guard.py write-flash 0x210000 .local/build/LABEL/src/build-ci/spike_template.bin`
(the image only, never `ota_data_initial.bin`, the bootloader or the table), then a power cycle by the user. It needs more
user actions and leaves the image state without a pending confirmation, so prefer the bundle.

## If a spike does not come up

What brings the board back, in the order to try:

1. The spike's own crash counting: a panic or watchdog reset after `esp_iris_boot_probe()` is counted per image;
   at the third in a row Iris restarts into Vibe Mode by itself.
2. `guard.py enter-vibe`, when Iris still answers (a hung spike usually still does).
3. The hardware route: hold the AI button during a reset; the retained bootloader reads that pin and boots Vibe Mode for
   that boot only. (Documented by the vendor and read in the bootloader source; plan 01-17 is the one that proves it on this board.)
4. ROM mode with the BOOT button and the guard's `write-flash` of the product `main_app` image.

The ESP-IDF rollback (`CONFIG_BOOTLOADER_APP_ROLLBACK_CONFIRM_BY_APP`) does not rescue a spike by itself: with `main_app` as the
only OTA slot, the bootloader marks an unconfirmed image aborted and then tries every slot, including the same image.
`spike_mark_healthy()` still runs, so that a pending image is confirmed and the update ends in the state the vendor tooling expects (read from `bootloader_utility.c` of the pinned IDF; not exercised on the board).

## Restore the product

The unmodified product with the memory probe is `.local/build/baseline-probe-a`. Pack its `main_app` image the same way
(`--build-dir .local/build/baseline-probe-a/src/build-ci`) and install the bundle with `guard.py iris-update`; check that
`guard.py iris-status` reports `Mosaico-Claw` 0.8.1 in `normal` mode with `crash_count` 0.
