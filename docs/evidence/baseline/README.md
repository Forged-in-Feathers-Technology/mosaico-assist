# Baseline: the unmodified pinned build on the board (plan 01-09, FND-03)

Everything here was read from the board on 2026-11-25 through `tools/board/guard.py` (installs,
status, Vibe Mode transitions) and, for the log, the vendor CLI's read-only `iris logs --snapshot`.
Device ID, Boot ID, MAC, USB serial and addresses are not recorded in tracked files. Hash values
are the first 8 hex digits.

## Task 1: the unmodified upstream build, installed through the guard

Build: `baseline-a` of plan 01-04 (commit `ecb59355301c`, GSP on, no spike flag), bundle
`Mosaico-Claw-system-update.irisfw`, 6,182,394 bytes, manifest release `0.8.1`,
`minimum_recovery_version` `0.2.0`.

### Before the install (the dump gate, D-13, was open: `guard.py gate` exit 0)

| item | value |
| --- | --- |
| `guard.py identify` | one board, app mode |
| `project_name`, `app_version` | `Mosaico-Claw` 0.8.0 (the factory application) |
| `firmware_mode` | `normal` |
| `crash_count` | 0 |
| other ESP devices on the bus | their by-id names listed before and after (md5 equal); nothing held the Mosaico's two Iris ports |

### The bundle against the dump (T-01-31)

| check | result |
| --- | --- |
| components | four: `partition_table` at 0x8000, `application` at 0x210000, `data` at 0x9E0000 (ui_apps), `data` at 0xD00000 (system); nothing at the bootloader, otadata, nvs, vibe_mode, sysmeta, phy_init or coredump |
| the bundle's partition table sha256 | `637a8e4a`, equal to the dump sentinel's table hash and to the live inventory's |
| `policy.check_bundle_manifest` (inside `guard.py iris-update`) | accepted |

### The install

`guard.py iris-update --bundle .local/build/baseline-a/src/build-ci/Mosaico-Claw-system-update.irisfw`
exited **0** after 94 s. The vendor CLI accepted it, so the fallback (ROM mode and
`write-flash`) was **not** used. Its progress lines, in order: transfer, per-image readback
verification of `main_app`, `ui_apps` and `system`, "protected component already matches;
skipping write: id=1" for the partition table (the vendor skipped the write because the bytes
were already equal), commit, `succeeded 100.0%`, then "validation: target firmware and system
partitions are healthy". This plan issued no erase command; the vendor's on-device update erases
its own target data partitions (`ui_apps`, `system`) before receiving them, which the device log shows
("erasing data partition before receive"). Both are inside the allowed ranges.

### After the install (application mode)

| item | value |
| --- | --- |
| `project_name`, `app_version` | `Mosaico-Claw` **0.8.1** |
| `firmware_mode` | `normal` (this board's name for application mode; it never reports `application`) |
| Device ID | the same as before (compared, not printed) |
| Boot ID | new (the board restarted into the installed image) |
| `crash_count`, `crash_loop_triggered`, `crash_recovery_pending` | 0, false, false |
| `reset_reason` | 3 (software reset after the update) |
| partition table, bootloader sha256 | `637a8e4a`, `46ebaa95`: unchanged |
| 92 s uptime, a second read | still 0.8.1, `normal`, `crash_count` 0 (no rollback to the old image) |

The vendor log snapshot after the boot shows no `panic`, `abort`, `Guru`, `backtrace`, `rollback`
or crash line. The only `E (...)` line is `gpio_install_isr_service ... already installed` (a benign
duplicate-install message; not compared with the factory image). The app logged `Returned from app_main()` and the Wi-Fi station
came up. There is no explicit "mark healthy" log line in this build; "boots" here means the
status above (right version, `normal`, crash counters zero, still running after 90 s).

One log fact for later plans: the retained Iris log buffer printed `ESP-Iris: log buffer overflow;
2850 bytes lost` between the update and the new application's boot, and the new boot's first
2.5 s are missing from the snapshot. A mark printed in the first seconds of `app_main` can be
lost from the live stream, which is what the probe's 10 s replay (plan 01-21) is for.

### FND-03: Vibe Mode by software, after the install

`guard.py enter-vibe` (vendor `iris test enter-recovery`), then `guard.py leave-vibe`
(vendor `iris restart`), each exit 0 and each checked by the guard against `firmware_mode`.
The guard checks only the mode; Device ID and Boot ID were compared here from two status reads.

| step | `firmware_mode` | `project_name` | `app_version` | Device ID | Boot ID |
| --- | --- | --- | --- | --- | --- |
| before | `normal` | `Mosaico-Claw` | 0.8.1 | (reference) | (reference) |
| after `enter-vibe` | `recovery` | `vibe-mode` | 0.4.1 | same | new |
| after `leave-vibe` | `normal` | `Mosaico-Claw` | 0.8.1 | same | new |

`vibe_mode_version`: **0.4.1** (the `app_version` of the `vibe-mode` project; the requirement is
0.2.0 or newer). Layout `mosaico-retained-test-2m-v2`, version 5, equal in both modes; table and
bootloader hashes equal in both modes; `crash_count` 0 in both.

Vibe Mode capability list as the device reports it (`capability_names`, mask 2080639):
`log`, `events`, `status`, `time_sync`, `screen`, `ota`, `crash`, `rpc`, `jobs`, `image`,
`audio`, `mirror`, `files`, `system_update`, `system_inventory`, `task_memory`, `restart`,
`input`. `required_features` is 0.

Not seen: the board did not enter Vibe Mode on its own after the update or after `leave-vibe`
(it did once after the ROM-mode dump in plan 01-08; that sequence was not repeated here).
The AI-button hardware route to Vibe Mode is recorded by plan 01-17.
