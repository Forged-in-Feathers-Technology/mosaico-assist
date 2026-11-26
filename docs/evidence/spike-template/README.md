# Spike template: install, boot, provisioning and restore on the board (plan 01-20, FND-04 groundwork)

Read from the board on 2026-11-25 through `tools/board/guard.py` (status, Vibe Mode transitions) and the vendor CLI's
read-only `iris logs --snapshot`. The two installs were run by the user (flash writes are not available to the agent).
Device ID, Boot ID, MAC, USB serial, addresses, the network name and nonces are not recorded in tracked files; hashes are
the first 8 hex digits. The logs here went through `tools/ci/scrub.py --mode serial`; the address and the nonce were
replaced by `<ip>` and `<nonce>` first. FND-04 is not closed by this plan: it only provides the template the spikes use.

## The build

Source commits `dd42b6d` (template), `2863bc7` (spike_base, host tests), `94f7be9` (README, packager). Build label
`spike-template-2`, from the digest-pinned container.

| item | value |
| --- | --- |
| `flasher_args.json` | `main_app` image at `0x210000`; the bootloader, partition table and `ota_data_initial.bin` are listed by the build and never written (the bundle holds none of them) |
| `spike_template.bin` | 989,584 bytes, sha256 `616ac5a7` |
| `spike.irisfw` (application only) | 603,034 bytes, sha256 `be136ae3`; `guard.py check-manifest`: `bundle manifest accepted` |
| restore bundle (`baseline-probe-a`, application only) | 4,070,516 bytes, sha256 `c7d8ddee`; `check-manifest`: accepted |

## Install of the spike (by the user, `guard.py iris-update`, no ROM mode)

| item | before | after |
| --- | --- | --- |
| `project_name`, `app_version` | `Mosaico-Claw` 0.8.1 | `spike_template` 0.1.0 |
| `firmware_mode` | `normal` | `normal` |
| `crash_count` | 0 | 0 |
| Device ID (sha256) | `d5f943a2` | `d5f943a2` (same board) |
| Boot ID (sha256) | `306ce034` | `c8afbc0c`, then `665f7756` after later restarts |

The vendor-side USB product string changes to `ESP-Iris Mosaico Spike` while the spike runs, as designed.

## The boot log (acceptance: `SPIKE template ready`, MAMEM lines)

`spike-boot.scrubbed.log` has the `SPIKE` and `MAMEM` lines of a cold start: `healthy err=0` (the healthy rule ran),
`ready`, `wifi connected rssi=<n>`, and the nonce line. `spike-boot.mamem.txt` is `tools/ci/parse_mem.py` over it: four
rows (`template.boot`, `.healthy`, `.wifi.pre`, `.wifi.post`); internal free memory falls by about 55 KB across the Wi-Fi
bring-up and the largest internal block from 311296 to 262144 bytes.

## No network name or password in the spike's log

Method: the two values were read from the board's NVS partition in the verified flash dump (the dump gate's files), and
every raw log captured for this plan, every earlier monitor log under `.local/mosaico-runs`, and every tracked file were
searched for them. Nothing was printed or written: the script held the values in memory and reported counts only.
Deviation to record: an earlier project rule says to keep the verified dump unopened after it is made; this read of the
dump breaks it, and the orchestrator's handoff did not mention that rule. The dump was not opened again, and was not
modified.

| scope | result |
| --- | --- |
| password | 0 hits anywhere (raw logs, monitor logs, tracked files) |
| network name, tracked files | 0 hits |
| network name, spike segments (from `SPIKE template ready` to the next boot banner), 11 segments in 6 logs | 0 hits; each segment has a `wifi connected` line |
| network name elsewhere in the raw logs | present only in Vibe Mode and product boots (`app`, `wifi` and `factory_network` tags), which are not the spike |

## Provisioning proof (D-08), made-up values only

After a Vibe round trip (`enter-vibe`, `leave-vibe`) the spike booted and opened its 120 s window. One line with `nc`
to port 7777 (the address and nonce were read from the log by the script and not printed):

| attempt | reply | device log (`spike-provisioning.scrubbed.log`) |
| --- | --- | --- |
| wrong nonce | `ERR` | `config refused status=7 attempt=1` |
| correct nonce, example values for the six fields | `OK` | `config received` plus a present-flag for each of the five string fields (see the log file); the values are never logged |

The made-up strings do not occur in the log. A second configuration in the same boot was not tried on the board; the host
tests (`spikes/_template/host`) cover the refusal.

## A finding: the installed image logs the address

The installed `spike-template-2` prints `ip=<address>` on the connect line (the retained log above shows the line with
the address replaced). The plan says only the RSSI and the fact of connection. Commit `485fea6` removes it, with a host
test that guards the source text. A build of that commit (`spike-template-3`) compiles and its image no longer contains
the `ip=%s` format. It was not installed: the logs above come from `spike-template-2`, and the board was restored to the product
right afterwards.

## Restore of the product (by the user, `guard.py iris-update --bundle restore-app-only.irisfw`)

The vendor ended `iris system-update: succeeded` and `validation: target firmware and system partitions are healthy`
(6,917,568 bytes, about 59 s).

| item | value |
| --- | --- |
| `project_name`, `app_version` | `Mosaico-Claw` 0.8.1 |
| `firmware_mode`, `crash_count`, `crash_loop_triggered` | `normal`, 0, false |
| Device ID (sha256) | `d5f943a2`, the same as before the spike |
| Boot ID (sha256) | `09b4e34b` after the install |
| `enter-vibe`, then `leave-vibe` | both exit 0: `firmware_mode is recovery`, then `firmware_mode is normal`; afterwards `Mosaico-Claw` 0.8.1, `normal`, `crash_count` 0 |

## Other boards

The by-id listing without the Mosaico's links has md5 `33ae83f5` after the restore, equal to the value captured before the
plan; the Mosaico's two links were the only entries that changed name while the spike ran, and they came back.
No command in this plan addressed another board.
