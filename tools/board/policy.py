#!/usr/bin/env python3
"""What may be written to the ESP-Mosaico flash, decided without touching the board.

This module is the whole decision. guard.py asks it before it spawns anything and
session.py asks it again inside the open esptool session, so a stale or edited plan
file cannot widen what is written.

    Tier.ALLOW   wholly inside main_app, ui_apps or system (nvs only with allow_nvs)
    Tier.ASK     bootloader, partition table, otadata: written only when the bytes
                 already equal the verified dump, or the user approved this exact part
    Tier.REFUSE  everything else: vibe_mode, sysmeta, phy_init, coredump, the gaps
                 between partitions, offset 0, anything above 16 MiB, and any range
                 that is not wholly inside one region

The partition geometry is parsed from partitions_16MB.csv and sdkconfig.defaults. Only
the *roles* of the partition names are written here: a name that is not listed in
ROLE_BY_NAME is refused, so a renamed or added partition never widens the allow list.

Why there is no bypass flag
---------------------------
There is deliberately no option, environment variable or file that skips the identity
check, the range check or the dump check, not for a bench session either. Every bypass
that was ever added "just for now" to a flashing tool is the one that later wipes the
recovery partition. A range the policy refuses is changed in this file, under review and
with a test, never at the command line. The user's own, separate esptool is the escape
hatch for a deliberate exception; Claude does not use it.

Limits, stated plainly: this is a guard against accidents and against a wrong argument,
not a sandbox. The agent and the user share one Unix account, so nothing here can stop a
process that runs esptool directly. The rule that Claude only writes through guard.py is
a project rule that this module makes easy to follow and tests make hard to break by
mistake.
"""
from __future__ import annotations

import dataclasses
import enum
import hashlib
import json
import re
import struct
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# Chip and flash facts, not partition geometry. Flash size is confirmed by flash-id in 01-08.
FLASH_SIZE = 0x1000000
SECTOR = 0x1000
BOOTLOADER_OFFSET = 0x2000          # esptool and esptool-js BOOTLOADER_FLASH_OFFSET for ESP32-S31
PARTITION_TABLE_SIZE = 0x1000
CHIP_NAME = "ESP32-S31"
CHIP_ID = 32                        # IMAGE_CHIP_ID, also the ROM USB product id
VENDOR_ID = 0x303A
APP_PID = 0x4002                    # ASSUMED (A2), unobserved until 01-08 writes board.json
ROM_PID = 0x0020
UPDATE_SCHEMA = "esp-iris-system-update/0.2"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_REFUSED = 3
EXIT_IDENTITY = 4
EXIT_GATE = 5
EXIT_CONFIRM = 6
EXIT_LOCKED = 7

SUBCOMMANDS = (
    "identify", "iris-status", "enter-rom", "dump", "gate", "write-flash",
    "verify-flash", "iris-update", "enter-vibe", "leave-vibe", "check-manifest",
)
NO_ARGUMENT_COMMANDS = frozenset(
    {"identify", "iris-status", "enter-rom", "gate", "enter-vibe", "leave-vibe"})

# Roles by partition name. Anything not listed here is refused (default deny).
ROLE_BY_NAME = {
    "main_app": "allow", "ui_apps": "allow", "system": "allow",
    "nvs": "nvs",
    "bootloader": "ask", "partition_table": "ask", "otadata": "ask",
}
REQUIRED_NAMES = ("main_app", "ui_apps", "system", "nvs", "otadata", "vibe_mode", "sysmeta")
BUNDLE_DATA_REGIONS = ("ui_apps", "system")


class Refusal(Exception):
    """A request the policy will not carry out. `code` is the guard's exit status."""

    code = EXIT_REFUSED


class Tier(enum.IntEnum):
    ALLOW = 0
    ASK = 1
    REFUSE = 2


# --------------------------------------------------------------------------- layout


@dataclasses.dataclass(frozen=True)
class Partition:
    name: str
    type: str
    subtype: str
    offset: int
    size: int

    @property
    def end(self):
        return self.offset + self.size


@dataclasses.dataclass(frozen=True)
class Region:
    name: str
    start: int
    end: int
    role: str       # allow | nvs | ask | refuse


@dataclasses.dataclass(frozen=True)
class Layout:
    partitions: tuple
    regions: tuple
    table_offset: int

    def region(self, name):
        for region in self.regions:
            if region.name == name:
                return region
        raise KeyError(name)


def parse_size(text):
    """Offsets and sizes as the IDF partition CSV writes them: 0x..., decimal, 8000K, 2M."""
    text = text.strip()
    match = re.fullmatch(r"(0[xX][0-9a-fA-F]+|[0-9]+)([kKmM]?)", text)
    if not match:
        raise ValueError("not a size or offset: %r" % text)
    value = int(match.group(1), 0)
    return value * {"": 1, "k": 1024, "m": 1024 * 1024}[match.group(2).lower()]


def load_partitions(csv_path=None):
    """Parse partitions_16MB.csv. Blank offsets are refused: every row must be explicit."""
    path = Path(csv_path) if csv_path else REPO_ROOT / "partitions_16MB.csv"
    partitions = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        fields = [field.strip() for field in line.split(",")]
        if len(fields) < 5 or not all(fields[:5]):
            raise ValueError("%s:%d: need name, type, subtype, offset and size" % (path, number))
        partitions.append(Partition(
            fields[0], fields[1], fields[2], parse_size(fields[3]), parse_size(fields[4])))
    return partitions


def read_table_offset(sdkconfig_path=None):
    path = Path(sdkconfig_path) if sdkconfig_path else REPO_ROOT / "sdkconfig.defaults"
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"CONFIG_PARTITION_TABLE_OFFSET=(0[xX][0-9a-fA-F]+|[0-9]+)", line.strip())
        if match:
            return int(match.group(1), 0)
    raise ValueError("CONFIG_PARTITION_TABLE_OFFSET not set in %s" % path)


def build_layout(partitions, table_offset):
    names = [p.name for p in partitions]
    if len(set(names)) != len(names):
        raise ValueError("duplicate partition name in the table")
    missing = [name for name in REQUIRED_NAMES if name not in names]
    if missing:
        raise ValueError("partition table lacks %s: policy cannot be built" % ", ".join(missing))
    if not BOOTLOADER_OFFSET < table_offset:
        raise ValueError("partition table offset 0x%x is not above the bootloader" % table_offset)
    regions = [
        Region("bootloader", BOOTLOADER_OFFSET, table_offset, ROLE_BY_NAME["bootloader"]),
        Region("partition_table", table_offset, table_offset + PARTITION_TABLE_SIZE,
               ROLE_BY_NAME["partition_table"]),
    ]
    for partition in partitions:
        regions.append(Region(partition.name, partition.offset, partition.end,
                              ROLE_BY_NAME.get(partition.name, "refuse")))
    regions.sort(key=lambda r: r.start)
    previous = None
    for region in regions:
        if region.end <= region.start:
            raise ValueError("region %s is empty" % region.name)
        if region.end > FLASH_SIZE:
            raise ValueError("region %s ends above the flash" % region.name)
        if previous and region.start < previous.end:
            raise ValueError("regions %s and %s overlap" % (previous.name, region.name))
        previous = region
    return Layout(tuple(partitions), tuple(regions), table_offset)


def load_layout(repo_root=None):
    root = Path(repo_root) if repo_root else REPO_ROOT
    return build_layout(load_partitions(root / "partitions_16MB.csv"),
                        read_table_offset(root / "sdkconfig.defaults"))


# --------------------------------------------------------------------------- ranges


def round_up(value, unit=SECTOR):
    return (value + unit - 1) // unit * unit


@dataclasses.dataclass(frozen=True)
class Decision:
    tier: Tier
    reason: str
    regions: tuple = ()


def classify(start, size, layout, allow_nvs=False):
    """Decide a write of `size` bytes at `start`. The end is rounded up to a whole sector."""
    if size <= 0:
        return Decision(Tier.REFUSE, "empty range")
    if start < 0 or start % SECTOR:
        return Decision(Tier.REFUSE, "start is not 0x1000 aligned")
    end = start + round_up(size)
    if end > FLASH_SIZE:
        return Decision(Tier.REFUSE, "range ends above the 16 MiB flash")
    touched = [r for r in layout.regions if r.start < end and start < r.end]
    covered = sum(min(r.end, end) - max(r.start, start) for r in touched)
    if covered != end - start:
        return Decision(Tier.REFUSE, "range includes space that belongs to no partition",
                        tuple(r.name for r in touched))
    names = tuple(r.name for r in touched)
    refused = [r.name for r in touched if r.role == "refuse"]
    if refused:
        return Decision(Tier.REFUSE, "intersects protected region %s" % ", ".join(refused), names)
    if len(touched) != 1:
        return Decision(Tier.REFUSE, "range crosses from %s into %s: one region per write"
                        % (names[0], names[-1]), names)
    region = touched[0]
    if region.role == "nvs":
        if allow_nvs:
            return Decision(Tier.ALLOW, "nvs, explicitly allowed", names)
        return Decision(Tier.REFUSE, "nvs holds the device's secrets: needs --allow-nvs", names)
    if region.role == "ask":
        return Decision(Tier.ASK, "%s changes how the board boots" % region.name, names)
    return Decision(Tier.ALLOW, "inside %s" % region.name, names)


def classify_range(start, size, layout=None, allow_nvs=False):
    return classify(start, size, layout or load_layout(), allow_nvs).tier


# --------------------------------------------------------------------------- partition table


class TableError(ValueError):
    pass


def decode_partition_table(data):
    """Decode an IDF partition table image to (name, type, subtype, offset, size) tuples.

    Independent of gen_esp32part.py, so the dump gate can re-check the table on every use.
    The MD5 entry is verified when present.
    """
    entries = []
    for index in range(len(data) // 32):
        chunk = data[index * 32:(index + 1) * 32]
        if chunk == b"\xff" * 32:
            return entries
        if chunk[:2] == b"\xeb\xeb":
            digest = hashlib.md5(data[:index * 32], usedforsecurity=False).digest()
            if chunk[16:] != digest:
                raise TableError("partition table MD5 entry does not match its content")
            continue
        magic, kind, subtype, offset, size, name, _flags = struct.unpack("<2sBBLL16sL", chunk)
        if magic != b"\xaa\x50":
            raise TableError("entry %d has no partition magic" % index)
        entries.append((name.split(b"\0", 1)[0].decode("ascii", "replace"), kind, subtype, offset, size))
    raise TableError("partition table has no end marker")


def table_matches(entries, layout):
    """True when the decoded table names exactly the partitions of the CSV, same offsets and sizes."""
    want = {p.name: (p.offset, p.size) for p in layout.partitions}
    got = {}
    for name, _kind, _subtype, offset, size in entries:
        if name in got:
            return False, "partition %s appears twice" % name
        got[name] = (offset, size)
    if got != want:
        extra = sorted(set(got) - set(want))
        absent = sorted(set(want) - set(got))
        moved = sorted(n for n in set(got) & set(want) if got[n] != want[n])
        parts = []
        if extra:
            parts.append("extra: " + ", ".join(extra))
        if absent:
            parts.append("missing: " + ", ".join(absent))
        if moved:
            parts.append("moved or resized: " + ", ".join(moved))
        return False, "; ".join(parts)
    return True, "matches partitions_16MB.csv"


def table_sha256(data):
    """The hash used for the table everywhere: the 4 KiB sector, padded with 0xFF."""
    return hashlib.sha256(data[:PARTITION_TABLE_SIZE].ljust(PARTITION_TABLE_SIZE, b"\xff")).hexdigest()


# --------------------------------------------------------------------------- write plans


@dataclasses.dataclass(frozen=True)
class Part:
    addr: int
    size: int
    sha256: str            # of the file bytes
    sha256_padded: str     # of the file bytes plus 0xFF up to a whole sector: what flash holds after the write
    head: bytes = b""      # first sector, only for the content checks of the ASK tier
    label: str = ""

    @property
    def padded_size(self):
        return round_up(self.size)


def make_part(addr, data, label=""):
    padded = hashlib.sha256()
    padded.update(data)
    padded.update(b"\xff" * (round_up(len(data)) - len(data)))
    return Part(addr, len(data), hashlib.sha256(data).hexdigest(), padded.hexdigest(),
                bytes(data[:SECTOR]), label)


@dataclasses.dataclass(frozen=True)
class PartVerdict:
    part: Part
    tier: Tier
    reason: str
    regions: tuple
    equal_to_dump: object   # True / False / None when not asked or no dump
    approved: bool


@dataclasses.dataclass(frozen=True)
class PlanVerdict:
    parts: tuple
    refusals: tuple
    pending: tuple          # ASK parts that differ from the dump and have no approval

    @property
    def exit_code(self):
        if self.refusals:
            return EXIT_REFUSED
        if self.pending:
            return EXIT_CONFIRM
        return EXIT_OK


def approval_covers(approval, part):
    """The user's approval file names the exact offset and file hash, nothing broader."""
    if not isinstance(approval, dict) or not isinstance(approval.get("parts"), list):
        return False
    for item in approval["parts"]:
        if (isinstance(item, dict) and item.get("addr") == part.addr
                and item.get("sha256") == part.sha256):
            return True
    return False


def _ask_content_problem(part, region, layout):
    if part.addr != region.start:
        return "%s must be written from its own start 0x%x" % (region.name, region.start)
    if region.name == "partition_table":
        try:
            entries = decode_partition_table(part.head[:part.size])
        except TableError as error:
            return "partition table does not decode: %s" % error
        ok, why = table_matches(entries, layout)
        if not ok:
            return "partition table differs from partitions_16MB.csv (%s)" % why
    elif region.name == "bootloader":
        if part.size < 16 or part.head[0] != 0xE9:
            return "bootloader image has no ESP image header"
        if struct.unpack("<H", part.head[12:14])[0] != CHIP_ID:
            return "bootloader image is not for %s (chip id %d)" % (CHIP_NAME, CHIP_ID)
    return None


def check_write_plan(parts, layout, *, allow_nvs=False, dump_sha256=None, approval=None):
    """Judge every part of a write. `dump_sha256(start, length)` reads the verified dump."""
    refusals = []
    verdicts = []
    if not parts:
        refusals.append("nothing to write")
    intervals = []
    for part in parts:
        name = "0x%x %s" % (part.addr, part.label) if part.label else "0x%x" % part.addr
        decision = classify(part.addr, part.size, layout, allow_nvs)
        equal, approved, tier, reason = None, False, decision.tier, decision.reason
        if tier is Tier.ASK:
            problem = _ask_content_problem(part, layout.region(decision.regions[0]), layout)
            if problem:
                tier, reason = Tier.REFUSE, problem
            elif dump_sha256 is not None:
                equal = dump_sha256(part.addr, part.padded_size) == part.sha256_padded
            if tier is Tier.ASK and not equal:
                approved = approval_covers(approval, part)
        if tier is Tier.REFUSE:
            refusals.append("%s: %s" % (name, reason))
        else:
            intervals.append((part.addr, part.addr + part.padded_size, name))
        verdicts.append(PartVerdict(part, tier, reason, decision.regions, equal, approved))
    intervals.sort()
    for before, after in zip(intervals, intervals[1:]):
        if after[0] < before[1]:
            refusals.append("%s overlaps %s" % (after[2], before[2]))
    pending = tuple(v for v in verdicts
                    if v.tier is Tier.ASK and not v.equal_to_dump and not v.approved)
    return PlanVerdict(tuple(verdicts), tuple(refusals), pending)


# --------------------------------------------------------------------------- bundle and web manifests


def check_bundle_manifest(manifest, layout, dump_table_sha256):
    """Judge an Iris System Update manifest. Raises Refusal.

    At the pinned utils commit a bundle can carry a recovery (Vibe Mode) or a bootloader
    component, so the kind and the target range of every component are checked here, not
    left to the vendor CLI.
    """
    problems = []
    if not isinstance(manifest, dict):
        raise Refusal("bundle manifest is not an object")
    if manifest.get("schema") != UPDATE_SCHEMA:
        problems.append("schema is %r, expected %s" % (manifest.get("schema"), UPDATE_SCHEMA))
    target = manifest.get("target")
    if not isinstance(target, dict) or target.get("chip_id") != CHIP_ID:
        problems.append("target chip id is not %d (%s)" % (CHIP_ID, CHIP_NAME))
    elif target.get("flash_size") != FLASH_SIZE:
        problems.append("target flash size is not 0x%x" % FLASH_SIZE)
    components = manifest.get("components")
    if not isinstance(components, list) or not 1 <= len(components) <= 8:
        raise Refusal("bundle has no component list of 1 to 8 entries")
    app = layout.region("main_app")
    table_offset = layout.table_offset
    for index, item in enumerate(components):
        if not isinstance(item, dict):
            problems.append("component %d is not an object" % index)
            continue
        kind, offset, size = item.get("kind"), item.get("target_offset"), item.get("size")
        name = "component %s (%s)" % (item.get("id", index), kind)
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (offset, size)):
            problems.append("%s has no integer offset and size" % name)
            continue
        if kind == "application":
            if offset != app.start:
                problems.append("%s targets 0x%x, not main_app 0x%x" % (name, offset, app.start))
                continue
            decision = classify(offset, size, layout)
            if decision.tier is not Tier.ALLOW:
                problems.append("%s: %s" % (name, decision.reason))
        elif kind == "data":
            decision = classify(offset, size, layout)
            if decision.tier is not Tier.ALLOW or decision.regions[0] not in BUNDLE_DATA_REGIONS:
                problems.append("%s at 0x%x is not wholly inside ui_apps or system: %s"
                                % (name, offset, decision.reason))
        elif kind == "partition_table":
            if offset != table_offset or size != PARTITION_TABLE_SIZE:
                problems.append("%s is not the table sector 0x%x" % (name, table_offset))
            elif item.get("sha256") != dump_table_sha256:
                problems.append("%s differs from the partition table in the dump" % name)
        else:
            problems.append("%s: kind %r is not accepted (only application, data, partition_table)"
                            % (name, kind))
    layout_hash = manifest.get("target_layout_sha256")
    if layout_hash not in (None, "0" * 64, dump_table_sha256):
        problems.append("target_layout_sha256 is not the layout of the dumped board")
    if problems:
        raise Refusal("bundle refused: " + "; ".join(problems))


def _walk_keys(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield path + "/" + str(key), item
            yield from _walk_keys(item, path + "/" + str(key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_keys(item, "%s[%d]" % (path, index))


def check_web_manifest(manifest, flasher_args, file_sizes, layout, *, allow_nvs=False, dump_equal=None):
    """Judge an ESP Web Tools manifest against the build's flasher_args.json. Raises Refusal.

    `file_sizes` maps each part path to its real size. `dump_equal(addr, path)` says whether a
    part equals the dump; without it an ASK-tier part is refused.
    ESP Web Tools erases a new install unless new_install_skip_erase is true or
    new_install_prompt_erase is true (the box it shows starts unticked); the reading comes
    from Observore's make_manifest.py, which learned it from the installer source, and is not
    re-verified here for esp-web-tools 10.5.2.
    """
    problems = []
    if not isinstance(manifest, dict) or not isinstance(manifest.get("builds"), list) or not manifest["builds"]:
        raise Refusal("manifest has no builds")
    for path, value in _walk_keys(manifest):
        key = path.rsplit("/", 1)[-1]
        if "erase" in key.lower() and key not in ("new_install_prompt_erase", "new_install_skip_erase"):
            problems.append("erase directive %s" % path)
    if not (manifest.get("new_install_skip_erase") is True or manifest.get("new_install_prompt_erase") is True):
        problems.append("a new install would erase the flash without asking "
                        "(set new_install_prompt_erase true; it is shown unticked)")
    args = flasher_args if isinstance(flasher_args, dict) else {}
    flash_files = args.get("flash_files")
    if not isinstance(flash_files, dict) or not flash_files:
        problems.append("flasher_args.json has no flash_files")
        flash_files = {}
    built = {}
    for offset_text, path in flash_files.items():
        try:
            built[int(offset_text, 0)] = Path(str(path)).name
        except ValueError:
            problems.append("flasher_args.json offset %r is not a number" % offset_text)
    if any("erase" in str(item).lower() for item in args.get("write_flash_args", [])):
        problems.append("flasher_args.json write_flash_args names an erase")
    parts = []
    for number, build in enumerate(manifest["builds"]):
        if not isinstance(build, dict) or build.get("chipFamily") != CHIP_NAME:
            problems.append("build %d chipFamily is not %r" % (number, CHIP_NAME))
            continue
        for part in build.get("parts") or []:
            path, offset = (part.get("path"), part.get("offset")) if isinstance(part, dict) else (None, None)
            if (not isinstance(path, str) or not isinstance(offset, int) or isinstance(offset, bool)
                    or path.startswith("/") or ".." in Path(path).parts):
                problems.append("build %d has a part without a plain path and integer offset" % number)
                continue
            if built.get(offset) != Path(path).name:
                problems.append("part %s at 0x%x is not in flasher_args.json flash_files" % (path, offset))
                continue
            parts.append((offset, path))
        if not build.get("parts"):
            problems.append("build %d has no parts" % number)
    intervals = []
    for offset, path in parts:
        size = file_sizes.get(path)
        if not isinstance(size, int) or size <= 0:
            problems.append("part %s has no known size" % path)
            continue
        decision = classify(offset, size, layout, allow_nvs)
        if decision.tier is Tier.REFUSE:
            problems.append("part %s at 0x%x: %s" % (path, offset, decision.reason))
        elif decision.tier is Tier.ASK:
            if dump_equal is None or not dump_equal(offset, path):
                problems.append("part %s at 0x%x: %s and is not byte-equal to the dump" % (path, offset, decision.reason))
        intervals.append((offset, offset + round_up(size), path))
    intervals.sort()
    for before, after in zip(intervals, intervals[1:]):
        if after[0] < before[1]:
            problems.append("part %s overlaps %s" % (after[2], before[2]))
    if problems:
        raise Refusal("manifest refused: " + "; ".join(problems))


# --------------------------------------------------------------------------- command line


@dataclasses.dataclass(frozen=True)
class Command:
    name: str
    pairs: tuple = ()
    out: str = ""
    bundle: str = ""
    manifest: str = ""
    allow_nvs: bool = False
    help: bool = False


_HEX = re.compile(r"0[xX][0-9a-fA-F]+")

FLAG_REASONS = {
    "--force": "--force would let esptool overwrite what its own checks protect",
    "-e": "erasing is not offered", "--erase-all": "erasing is not offered",
    "--no-stub": "dump and flashing need the stub flasher; --no-stub is not offered",
    "--port": "there is no port argument: the guard finds the board by identity",
    "-p": "there is no port argument: the guard finds the board by identity",
    "--chip": "the chip is fixed", "-c": "the chip is fixed",
    "--before": "reset behaviour is fixed", "--after": "reset behaviour is fixed",
    "--no-compress": "flash arguments are fixed", "--flash-mode": "flash arguments are fixed",
    "--flash-size": "flash arguments are fixed", "--flash-freq": "flash arguments are fixed",
}
NOT_OFFERED = {
    "erase-flash", "erase_flash", "erase-region", "erase_region", "merge-bin", "merge_bin",
    "read-flash", "read_flash", "write-flash-status", "write_flash_status", "recover",
    "flash", "app-update", "system-update", "load-ram", "run", "elf2image",
}


def check_argv(argv):
    """Turn argv into a Command or raise Refusal. Pure: runs before anything else."""
    argv = list(argv)
    if not argv:
        raise Refusal("no subcommand; use --help")
    for token in argv:
        if token.startswith("@"):
            raise Refusal("argument files (%s) are not offered" % token)
        if "ttyACM" in token or "ttyUSB" in token or token.startswith("/dev/"):
            raise Refusal("%r: device paths are not accepted; the guard finds the board by "
                          "USB serial and /dev/serial/by-id" % token)
    first = argv[0]
    if first in ("-h", "--help"):
        if len(argv) != 1:
            raise Refusal("--help takes no other argument")
        return Command("help", help=True)
    if first not in SUBCOMMANDS:
        if first in NOT_OFFERED:
            raise Refusal("%s is not offered" % first)
        if first.startswith("-"):
            raise Refusal(FLAG_REASONS.get(first, "unknown flag %s" % first))
        raise Refusal("unknown subcommand %r" % first)
    rest = argv[1:]
    if rest in (["-h"], ["--help"]):
        return Command(first, help=True)
    flags = [t for t in rest if t.startswith("-")]

    def reject_flags(allowed):
        for flag in flags:
            bare = flag.split("=", 1)[0]
            if bare not in allowed:
                raise Refusal(FLAG_REASONS.get(bare, "unknown flag %s for %s" % (flag, first)))

    if first in NO_ARGUMENT_COMMANDS:
        if rest:
            reject_flags(())
            raise Refusal("%s takes no arguments" % first)
        return Command(first)
    if first == "dump":
        reject_flags(("--out",))
        if len(rest) == 2 and rest[0] == "--out" and not rest[1].startswith("-"):
            return Command(first, out=rest[1])
        if len(rest) == 1 and rest[0].startswith("--out=") and len(rest[0]) > 6:
            return Command(first, out=rest[0][6:])
        raise Refusal("usage: dump --out DIR")
    if first == "iris-update":
        reject_flags(("--bundle",))
        if len(rest) == 2 and rest[0] == "--bundle" and not rest[1].startswith("-"):
            return Command(first, bundle=rest[1])
        if len(rest) == 1 and rest[0].startswith("--bundle=") and len(rest[0]) > 9:
            return Command(first, bundle=rest[0][9:])
        raise Refusal("usage: iris-update --bundle FILE")
    if first == "check-manifest":
        reject_flags(())
        if len(rest) == 1:
            return Command(first, manifest=rest[0])
        raise Refusal("usage: check-manifest FILE")
    # write-flash and verify-flash
    allowed = ("--allow-nvs",) if first == "write-flash" else ()
    reject_flags(allowed)
    if rest.count("--allow-nvs") > 1:
        raise Refusal("--allow-nvs given twice")
    positional = [t for t in rest if t != "--allow-nvs"]
    if len(positional) < 2 or len(positional) % 2:
        raise Refusal("usage: %s ADDR FILE [ADDR FILE ...]" % first)
    pairs = []
    for address, path in zip(positional[0::2], positional[1::2]):
        if not _HEX.fullmatch(address):
            raise Refusal("%r is not a 0x hexadecimal address" % address)
        pairs.append((int(address, 16), path))
    return Command(first, pairs=tuple(pairs), allow_nvs="--allow-nvs" in rest)


# --------------------------------------------------------------------------- interrupted sessions


def interrupted_write(log):
    """The write steps a session log says were started and never completed, else None."""
    if not isinstance(log, dict) or log.get("complete") is not False:
        return None
    plan = log.get("plan") if isinstance(log.get("plan"), dict) else {}
    return [s for s in plan.get("steps", []) if isinstance(s, dict) and s.get("op") == "write"]


def verify_clears(log, plan):
    """True when `plan` verifies every write the incomplete session started, by offset and hash."""
    writes = interrupted_write(log)
    if not writes:
        return False
    verified = {(s.get("addr"), s.get("sha256")) for s in plan.get("steps", [])
                if isinstance(s, dict) and s.get("op") == "verify"}
    return all((w.get("addr"), w.get("sha256")) in verified for w in writes)


def loads_strict(text):
    """json.loads that refuses duplicate keys: a manifest must not say two things."""
    def pairs(items):
        keys = [k for k, _ in items]
        if len(set(keys)) != len(keys):
            raise Refusal("duplicate key in JSON")
        return dict(items)
    try:
        return json.loads(text, object_pairs_hook=pairs)
    except ValueError as error:
        raise Refusal("not valid JSON: %s" % error)
