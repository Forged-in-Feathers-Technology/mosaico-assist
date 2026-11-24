#!/usr/bin/env python3
"""The only way Claude writes to the ESP-Mosaico board.

Every board command goes through here. The guard finds the board by USB identity,
asks policy.py about every range and argument before anything is spawned, requires the
verified 16 MB dump (D-13) before anything can write, and hands esptool work to
session.py as a JSON plan.

    guard.py identify | iris-status | enter-rom | dump --out DIR | gate
             | write-flash [--allow-nvs] ADDR FILE [ADDR FILE ...]
             | verify-flash ADDR FILE [ADDR FILE ...]
             | iris-update --bundle FILE | enter-vibe | leave-vibe | check-manifest FILE

Exit codes: 0 ok, 1 a spawned session or vendor command failed, 3 refused by policy,
4 identity failure, 5 dump gate not satisfied, 6 needs a user step or explicit
confirmation, 7 another guard run holds the board lock.

There is no bypass: no flag, environment variable or file skips the identity, range or
dump checks. policy.py explains why and what the guard cannot do.
"""
from __future__ import annotations

import contextlib
import dataclasses
import datetime
import fcntl
import filecmp
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))

import policy  # noqa: E402
import session  # noqa: E402
from policy import Refusal  # noqa: E402


class IdentityError(Refusal):
    code = policy.EXIT_IDENTITY


class GateError(Refusal):
    code = policy.EXIT_GATE


class NeedsConfirmation(Refusal):
    code = policy.EXIT_CONFIRM


class LockHeld(Refusal):
    code = policy.EXIT_LOCKED


# --------------------------------------------------------------------------- context


def default_spawn(argv, **kwargs):
    return subprocess.run(argv, capture_output=True, text=True, **kwargs)


@dataclasses.dataclass
class Context:
    """Everything the guard touches outside itself, so tests can replace it."""

    local: Path
    repo: Path
    layout: object
    sysfs_root: Path = Path("/sys")
    byid_dir: Path = Path("/dev/serial/by-id")
    spawn: object = default_spawn
    session_runner: object = None       # (plan: dict) -> int; default writes plan.json and spawns session.py
    sleep: object = time.sleep
    clock: object = time.monotonic
    out: object = None
    err: object = None

    def __post_init__(self):
        self.out = self.out or sys.stdout
        self.err = self.err or sys.stderr

    @classmethod
    def default(cls):
        import local_paths
        repo = Path(__file__).resolve().parents[2]
        return cls(local=local_paths.local_dir(), repo=repo, layout=policy.load_layout(repo))

    def say(self, text):
        print(text, file=self.out)

    def warn(self, text):
        print(text, file=self.err)

    @property
    def vendor_cli(self):
        return self.repo / "third-party/esp-mosaico-utils/mosaico-tools/mosaico.py"

    @property
    def board_python(self):
        return self.local / "venv-board/bin/python"


# --------------------------------------------------------------------------- lock


@contextlib.contextmanager
def board_lock(local):
    """One guard run at a time. A second run is refused, not queued."""
    fd = os.open(str(Path(local) / "board.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise LockHeld("another guard run holds the board lock; wait for it to finish")
    try:
        yield
    finally:
        os.close(fd)  # closing releases the flock


# --------------------------------------------------------------------------- identity


@dataclasses.dataclass(frozen=True)
class Board:
    mac: str
    usb_serial: str
    app_pid: int
    rom_pid: int
    device_id: str


def _normal_serial(text):
    return re.sub(r"[^0-9a-f]", "", str(text).lower())


def _id_value(value, default):
    if value is None:
        return default
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return int(str(value), 0)


def load_board(local):
    """The identity file 01-08 writes. A missing or malformed file is an identity failure."""
    path = Path(local) / "board.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise IdentityError("no board identity: %s does not exist (01-08 writes it)" % path.name)
    except (OSError, ValueError) as error:
        raise IdentityError("board.json is unreadable: %s" % error)
    mac = data.get("mac") if isinstance(data, dict) else None
    if not isinstance(mac, str) or not re.fullmatch(r"[0-9a-f]{12}", mac):
        raise IdentityError("board.json has no mac of 12 lowercase hex digits")
    try:
        return Board(mac, _normal_serial(data.get("usb_serial", "")),
                     _id_value(data.get("app_pid"), policy.APP_PID),
                     _id_value(data.get("rom_pid"), policy.ROM_PID),
                     str(data.get("device_id", "")))
    except ValueError:
        raise IdentityError("board.json has an unreadable product id")


@dataclasses.dataclass(frozen=True)
class Candidate:
    devpath: Path
    vid: int
    pid: int
    serial: str
    mode: str       # "app" or "rom"


def _text(path):
    try:
        return Path(path).read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None


def find_board(board, sysfs_root=Path("/sys")):
    """The one USB device that is this board. Reads sysfs only; opens no port.

    Matches vendor id 0x303a, the app or ROM product id, and a USB serial equal to the
    stored MAC. Zero matches and two matches are both refused.
    """
    wanted = {board.mac} | ({board.usb_serial} if board.usb_serial else set())
    matches = []
    root = Path(sysfs_root) / "bus/usb/devices"
    try:
        entries = sorted(root.iterdir())
    except OSError:
        entries = []
    for entry in entries:
        if ":" in entry.name:        # interfaces, not devices
            continue
        vid, pid, serial = (_text(entry / n) for n in ("idVendor", "idProduct", "serial"))
        if None in (vid, pid, serial):
            continue
        try:
            vid, pid = int(vid, 16), int(pid, 16)
        except ValueError:
            continue
        if vid != policy.VENDOR_ID or pid not in (board.app_pid, board.rom_pid):
            continue
        if _normal_serial(serial) not in wanted:
            continue
        mode = "app" if pid == board.app_pid else "rom"
        matches.append(Candidate(Path(os.path.realpath(entry)), vid, pid, serial, mode))
    if not matches:
        raise IdentityError("no USB device with vendor 0x%04x and this board's serial is attached"
                            % policy.VENDOR_ID)
    if len(matches) > 1:
        raise IdentityError("%d USB devices match this board's identity; refusing to guess" % len(matches))
    return matches[0]


@dataclasses.dataclass(frozen=True)
class Identity:
    candidate: Candidate
    port: str           # a /dev/serial/by-id path, never a ttyACM number
    mode: str


def port_for(candidate, sysfs_root, byid_dir):
    """The by-id link of the board's first interface, found without opening anything."""
    found = []
    try:
        links = sorted(Path(byid_dir).iterdir())
    except OSError:
        links = []
    for link in links:
        if not link.name.endswith("-if00"):
            continue
        tty = Path(os.path.realpath(link)).name
        interface = Path(os.path.realpath(Path(sysfs_root) / "class/tty" / tty / "device"))
        if candidate.devpath == interface or candidate.devpath in interface.parents:
            found.append(link)
    return found


def require_identity(board, ctx):
    """The board is attached, is exactly one device, and its by-id name resolves to it."""
    candidate = find_board(board, ctx.sysfs_root)
    ports = port_for(candidate, ctx.sysfs_root, ctx.byid_dir)
    if len(ports) != 1:
        raise IdentityError("%d /dev/serial/by-id names resolve to the matched board's first "
                            "interface; need exactly one" % len(ports))
    return Identity(candidate, str(ports[0]), candidate.mode)


# --------------------------------------------------------------------------- dump gate


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclasses.dataclass(frozen=True)
class DumpGate:
    directory: Path
    image: Path
    table_sha256: str

    def sha256_range(self, start, length):
        """sha256 of dump[start:start+length], padded with 0xFF if the dump ended."""
        with open(self.image, "rb") as handle:
            handle.seek(start)
            data = handle.read(length)
        return hashlib.sha256(data.ljust(length, b"\xff")).hexdigest()


SENTINEL_KEYS = ("mac", "sha256_a", "sha256_b", "size", "partition_table_sha256", "dump_dir", "created_at")


def require_dump_gate(local, board, layout, repo=None):
    """D-13: no write until two equal dumps, the decoded table and the MAC all check out.

    The sentinel is not trusted for its hashes: both images are re-hashed on every use.
    """
    path = Path(local) / "dump_gate.json"
    try:
        sentinel = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise GateError("no dump sentinel: run dump (in ROM mode) and verify it first")
    except (OSError, ValueError) as error:
        raise GateError("dump sentinel is unreadable: %s" % error)
    if not isinstance(sentinel, dict) or any(k not in sentinel for k in SENTINEL_KEYS):
        raise GateError("dump sentinel lacks one of: " + ", ".join(SENTINEL_KEYS))
    if sentinel["mac"] != board.mac:
        raise GateError("dump sentinel belongs to a different board")
    if sentinel["sha256_a"] != sentinel["sha256_b"]:
        raise GateError("the two dumps differ: sha256_a != sha256_b")
    if sentinel["size"] != policy.FLASH_SIZE:
        raise GateError("dump size is not the full 0x%x bytes" % policy.FLASH_SIZE)
    directory = Path(str(sentinel["dump_dir"]))
    if not directory.is_absolute() or not directory.is_dir():
        raise GateError("dump directory is missing")
    if repo is not None:
        resolved = Path(os.path.realpath(directory))
        root = Path(os.path.realpath(repo))
        if resolved == root or root in resolved.parents:
            raise GateError("dump directory is inside the repository")
    info = directory.stat()
    if info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise GateError("dump directory must be mode 700 and owned by you")
    images = []
    for name, key in (("a.bin", "sha256_a"), ("b.bin", "sha256_b")):
        image = directory / name
        try:
            info = image.stat()
        except OSError:
            raise GateError("%s is missing from the dump directory" % name)
        if info.st_size != policy.FLASH_SIZE or info.st_mode & 0o077:
            raise GateError("%s must be 0x%x bytes and mode 600" % (name, policy.FLASH_SIZE))
        if sha256_file(image) != sentinel[key]:
            raise GateError("%s no longer matches its recorded hash" % name)
        images.append(image)
    with open(images[0], "rb") as handle:
        handle.seek(layout.table_offset)
        table = handle.read(policy.PARTITION_TABLE_SIZE)
    if policy.table_sha256(table) != sentinel["partition_table_sha256"]:
        raise GateError("the partition table in the dump does not match the sentinel")
    try:
        ok, why = policy.table_matches(policy.decode_partition_table(table), layout)
    except policy.TableError as error:
        raise GateError("the dumped partition table does not decode: %s" % error)
    if not ok:
        raise GateError("the dumped partition table differs from partitions_16MB.csv: %s" % why)
    return DumpGate(directory, images[0], sentinel["partition_table_sha256"])


# --------------------------------------------------------------------------- files


def read_parts(pairs):
    """Read each file once: its real path, size and hashes. Device nodes are never files here."""
    parts = []
    for address, name in pairs:
        path = Path(os.path.realpath(name))
        if str(path).startswith("/dev/"):
            raise Refusal("%s resolves to a device node" % name)
        try:
            info = path.stat()
        except OSError:
            raise Refusal("%s does not exist" % name)
        if not stat.S_ISREG(info.st_mode):
            raise Refusal("%s is not a regular file" % name)
        if info.st_size == 0 or info.st_size > policy.FLASH_SIZE:
            raise Refusal("%s is empty or larger than the flash" % name)
        parts.append((policy.make_part(address, path.read_bytes(), path.name), str(path)))
    return parts


def load_approval(local):
    path = Path(local) / "ask-approved.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")), path
    except (OSError, ValueError):
        return None, path


# --------------------------------------------------------------------------- session


def run_session(ctx, plan):
    """Hand a plan to session.py inside the board venv, or to the injected runner."""
    if ctx.session_runner is not None:
        return ctx.session_runner(plan)
    python = ctx.board_python
    if not python.is_file():
        raise NeedsConfirmation("the board venv is not installed (%s); installing it needs the "
                                "package approval in 01-04" % python)
    plan_path = ctx.local / "plan.json"
    fd = os.open(str(plan_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(plan, handle, indent=2, sort_keys=True)
    result = ctx.spawn([str(python), str(Path(__file__).resolve().parent / "session.py"), str(plan_path)])
    if result.stdout:
        ctx.say(result.stdout.rstrip())
    if result.stderr:
        ctx.warn(result.stderr.rstrip())
    return result.returncode


def make_plan(action, board, ident, steps, **extra):
    plan = {"version": 1, "action": action, "chip": policy.CHIP_NAME, "mac": board.mac,
            "mode": ident.mode, "port": ident.port, "steps": steps}
    plan.update(extra)
    return plan


# --------------------------------------------------------------------------- commands


def cmd_identify(cmd, ctx):
    board = load_board(ctx.local)
    ident = require_identity(board, ctx)
    ctx.say("board: mode=%s port=%s" % (ident.mode, ident.port))
    return policy.EXIT_OK


def cmd_gate(cmd, ctx):
    board = load_board(ctx.local)
    gate = require_dump_gate(ctx.local, board, ctx.layout, ctx.repo)
    ctx.say("dump gate satisfied: %s" % gate.directory)
    return policy.EXIT_OK


def cmd_write_flash(cmd, ctx):
    parts = read_parts(cmd.pairs)
    first = policy.check_write_plan([p for p, _ in parts], ctx.layout, allow_nvs=cmd.allow_nvs)
    if first.refusals:
        raise Refusal("; ".join(first.refusals))
    board = load_board(ctx.local)
    ident = require_identity(board, ctx)
    gate = require_dump_gate(ctx.local, board, ctx.layout, ctx.repo)
    require_no_interrupted_write(ctx)
    approval, approval_path = load_approval(ctx.local)
    verdict = policy.check_write_plan([p for p, _ in parts], ctx.layout, allow_nvs=cmd.allow_nvs,
                                      dump_sha256=gate.sha256_range, approval=approval)
    if verdict.refusals:
        raise Refusal("; ".join(verdict.refusals))
    if verdict.pending:
        for item in verdict.pending:
            ctx.warn("0x%x %s: equal to the dump: %s. To allow it, you create %s with "
                     '{"parts": [{"addr": %d, "sha256": "%s"}]}'
                     % (item.part.addr, item.part.label, bool(item.equal_to_dump), approval_path.name,
                        item.part.addr, item.part.sha256))
        raise NeedsConfirmation("%d part(s) change how the board boots and need your approval"
                                % len(verdict.pending))
    if ident.mode != "rom":
        raise NeedsConfirmation("the board is running its app; run enter-rom first")
    steps = []
    for part, path in parts:
        tier = "ask" if any(v.part is part and v.tier is policy.Tier.ASK for v in verdict.parts) else "allow"
        steps.append({"op": "write", "addr": part.addr, "file": path, "size": part.size,
                      "sha256": part.sha256, "tier": tier})
    for step in list(steps):
        steps.append(dict(step, op="verify"))
    plan = make_plan("write-flash", board, ident, steps, allow_nvs=cmd.allow_nvs,
                     reset="watchdog-reset")
    used = [v for v in verdict.parts if v.tier is policy.Tier.ASK and not v.equal_to_dump]
    if used:
        os.replace(approval_path, approval_path.with_name("ask-approved.consumed.json"))
    return policy.EXIT_OK if run_session(ctx, plan) == 0 else policy.EXIT_FAILED


def log_path(ctx):
    return ctx.local / "session.log.json"


def require_no_interrupted_write(ctx):
    """An interrupted write leaves complete=false; the next write waits for a verify."""
    writes = policy.interrupted_write(session.read_log(log_path(ctx)))
    if writes is not None:
        wanted = ", ".join("0x%x %s" % (w.get("addr", 0), str(w.get("sha256", ""))[:12]) for w in writes)
        raise NeedsConfirmation("an earlier write did not finish (%s). Run verify-flash with the same "
                                "offsets and files first" % (wanted or "no steps recorded: delete "
                                                             "session.log.json only after checking the board"))


def require_mode(ident, mode, hint):
    if ident.mode != mode:
        raise NeedsConfirmation("the board is in %s mode; %s" % (ident.mode, hint))


def cmd_verify_flash(cmd, ctx):
    parts = read_parts(cmd.pairs)
    verdict = policy.check_write_plan([p for p, _ in parts], ctx.layout, allow_nvs=True)
    if verdict.refusals:
        raise Refusal("; ".join(verdict.refusals))
    board = load_board(ctx.local)
    ident = require_identity(board, ctx)
    require_mode(ident, "rom", "run enter-rom first")
    steps = [{"op": "verify", "addr": part.addr, "file": path, "size": part.size, "sha256": part.sha256}
             for part, path in parts]
    plan = make_plan("verify-flash", board, ident, steps, allow_nvs=True, reset="no-reset")
    return policy.EXIT_OK if run_session(ctx, plan) == 0 else policy.EXIT_FAILED


def private_directory(path, repo):
    """The dump directory: outside the repository, mode 700, owned by the user."""
    path = Path(os.path.realpath(os.path.expanduser(path)))
    root = Path(os.path.realpath(repo))
    if path == root or root in path.parents:
        raise Refusal("the dump directory %s is inside the repository" % path)
    if path.exists():
        info = path.stat()
        if not path.is_dir() or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise Refusal("%s must be a directory with mode 700 owned by you" % path)
    else:
        if not path.parent.is_dir():
            raise Refusal("%s does not exist" % path.parent)
        path.mkdir(mode=0o700)
        os.chmod(path, 0o700)
    return path


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_dump(cmd, ctx):
    board = load_board(ctx.local)
    ident = require_identity(board, ctx)
    require_mode(ident, "rom", "run enter-rom first (a dump is read in ROM mode, with the stub)")
    directory = private_directory(cmd.out, ctx.repo)
    images = [directory / "a.bin", directory / "b.bin"]
    for image in images:
        if image.exists():
            raise Refusal("%s already exists; a dump is never overwritten" % image)
    steps = [{"op": "read", "addr": 0, "size": policy.FLASH_SIZE, "out": str(image)} for image in images]
    plan = make_plan("dump", board, ident, steps, reset="no-reset")
    if run_session(ctx, plan) != 0:
        return policy.EXIT_FAILED
    for image in images:
        try:
            info = image.stat()
        except OSError:
            raise GateError("the session finished but %s is missing" % image.name)
        if info.st_size != policy.FLASH_SIZE:
            raise GateError("%s is %d bytes, not 0x%x" % (image.name, info.st_size, policy.FLASH_SIZE))
        os.chmod(image, 0o600)
    digests = [sha256_file(image) for image in images]
    if digests[0] != digests[1] or not filecmp.cmp(images[0], images[1], shallow=False):
        raise GateError("the two reads of the flash differ; no sentinel written, do not flash")
    with open(images[0], "rb") as handle:
        handle.seek(ctx.layout.table_offset)
        table = handle.read(policy.PARTITION_TABLE_SIZE)
    try:
        ok, why = policy.table_matches(policy.decode_partition_table(table), ctx.layout)
    except policy.TableError as error:
        raise GateError("the partition table in the dump does not decode: %s" % error)
    if not ok:
        raise GateError("the board's partition table differs from partitions_16MB.csv (%s); "
                        "no sentinel written, do not flash" % why)
    sentinel = {"mac": board.mac, "sha256_a": digests[0], "sha256_b": digests[1], "size": policy.FLASH_SIZE,
                "partition_table_sha256": policy.table_sha256(table), "dump_dir": str(directory),
                "created_at": now_iso()}
    session.write_log(ctx.local / "dump_gate.json", sentinel)
    ctx.say("dump verified twice (sha256 equal, table matches the CSV); sentinel written")
    return policy.EXIT_OK


def cmd_enter_rom(cmd, ctx):
    board = load_board(ctx.local)
    ident = require_identity(board, ctx)
    if ident.mode == "rom":
        ctx.say("already in ROM mode")
        return policy.EXIT_OK
    if run_session(ctx, make_plan("enter-rom", board, ident, [])) != 0:
        return policy.EXIT_FAILED
    deadline = ctx.clock() + 30
    while ctx.clock() < deadline:
        try:
            found = find_board(board, ctx.sysfs_root)
        except IdentityError:
            found = None
        if found is not None and found.mode == "rom":
            ctx.say("board is in ROM mode")
            return policy.EXIT_OK
        ctx.sleep(0.5)
    ctx.warn("the board did not appear in ROM mode within 30 s. Do it by hand: power the board "
             "off, hold BOOT (left of the USB-C port), press POWER briefly, release BOOT, "
             "then run identify")
    raise NeedsConfirmation("ROM mode not reached")


def require_vendor_approval(ctx):
    """mosaico.py installs its own, unhashed, Iris requirements on first use (PACKAGES.md)."""
    if not (ctx.local / "vendor-approved").is_file():
        raise NeedsConfirmation("the vendor CLI installs unhashed packages on first use; the package "
                                "approval in 01-04 must be recorded by you as %s/vendor-approved first"
                                % ctx.local.name)


def vendor_argv(ctx, board, *words, as_json=False):
    argv = [sys.executable, str(ctx.vendor_cli), "--workspace", str(ctx.repo)]
    if as_json:
        argv.append("--json")
    argv += list(words)
    if board.device_id:
        argv += ["--device-id", board.device_id]
    return argv


def run_vendor(ctx, board, *words, as_json=False):
    result = ctx.spawn(vendor_argv(ctx, board, *words, as_json=as_json))
    if result.stderr:
        ctx.warn(result.stderr.rstrip())
    return result


def find_key(value, key):
    if isinstance(value, dict):
        if key in value:
            return value[key]
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            found = find_key(item, key)
            if found is not None:
                return found
    return None


def firmware_mode(ctx, board):
    result = run_vendor(ctx, board, "iris", "device-status", as_json=True)
    try:
        return find_key(json.loads(result.stdout), "firmware_mode")
    except ValueError:
        return None


def cmd_iris_status(cmd, ctx):
    board = load_board(ctx.local)
    require_identity(board, ctx)
    require_vendor_approval(ctx)
    result = run_vendor(ctx, board, "iris", "device-status", "--inventory", as_json=True)
    if result.stdout:
        ctx.say(result.stdout.rstrip())
    return policy.EXIT_OK if result.returncode == 0 else policy.EXIT_FAILED


def inspect_bundle(path, limit=32 * 1024 * 1024):
    """Read a .irisfw once: the manifest, every component hash, nothing extracted to disk."""
    real = Path(os.path.realpath(path))
    try:
        info = real.stat()
    except OSError:
        raise Refusal("%s does not exist" % path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise Refusal("%s is not a regular file of at most 32 MiB" % path)
    data = real.read_bytes()
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise Refusal("%s is not a bundle (zip)" % path)
    members = {i.filename: i for i in archive.infolist() if not i.is_dir()}
    if len(archive.infolist()) > 16 or sum(i.file_size for i in archive.infolist()) > 3 * limit:
        raise Refusal("bundle has too many or too large members")
    for name in members:
        if name.startswith("/") or ".." in Path(name).parts or "\\" in name:
            raise Refusal("bundle member %r has an unsafe name" % name)
    if "manifest.json" not in members or members["manifest.json"].file_size > 3072:
        raise Refusal("bundle has no manifest.json of at most 3072 bytes")
    manifest = policy.loads_strict(archive.read("manifest.json").decode("utf-8", "replace"))
    for item in manifest.get("components", []) if isinstance(manifest, dict) else []:
        name = item.get("file") if isinstance(item, dict) else None
        member = members.get(name)
        if member is None:
            raise Refusal("component file %r is not in the bundle" % (name,))
        payload = archive.read(member)
        if len(payload) != item.get("size") or hashlib.sha256(payload).hexdigest() != item.get("sha256"):
            raise Refusal("component %r does not match its manifest size and sha256" % name)
    return manifest, data, hashlib.sha256(data).hexdigest()


def stage_bundle(ctx, data, digest):
    """The vendor CLI gets this private copy, so the file inspected is the file installed."""
    directory = ctx.local / "staged"
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / (digest + ".irisfw")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    if sha256_file(path) != digest:
        raise Refusal("the staged bundle does not match what was inspected")
    return path


def cmd_iris_update(cmd, ctx):
    manifest, data, digest = inspect_bundle(cmd.bundle)
    board = load_board(ctx.local)
    ident = require_identity(board, ctx)
    gate = require_dump_gate(ctx.local, board, ctx.layout, ctx.repo)
    policy.check_bundle_manifest(manifest, ctx.layout, gate.table_sha256)
    require_no_interrupted_write(ctx)
    require_mode(ident, "app", "Iris updates go through the running app or Vibe Mode, not ROM mode")
    require_vendor_approval(ctx)
    staged = stage_bundle(ctx, data, digest)
    steps = [{"op": "write", "addr": c["target_offset"], "size": c["size"], "sha256": c["sha256"],
              "file": c["file"]} for c in manifest["components"]]
    plan = {"version": 1, "action": "iris-update", "bundle_sha256": digest, "steps": steps}
    session.write_log(log_path(ctx), {"complete": False, "plan": plan, "started_at": now_iso(), "done": []})
    result = run_vendor(ctx, board, "iris", "system-update", "--bundle", str(staged))
    if result.stdout:
        ctx.say(result.stdout.rstrip())
    if result.returncode != 0:
        return policy.EXIT_FAILED
    session.write_log(log_path(ctx), {"complete": True, "plan": plan, "finished_at": now_iso()})
    return policy.EXIT_OK


def _transition(ctx, words, want, label):
    board = load_board(ctx.local)
    ident = require_identity(board, ctx)
    require_dump_gate(ctx.local, board, ctx.layout, ctx.repo)
    require_no_interrupted_write(ctx)
    require_mode(ident, "app", "Iris commands need the running app or Vibe Mode")
    require_vendor_approval(ctx)
    result = run_vendor(ctx, board, *words)
    if result.returncode != 0:
        return policy.EXIT_FAILED
    seen = None
    for _ in range(5):
        seen = firmware_mode(ctx, board)
        if seen == want:
            ctx.say("%s: firmware_mode is %s" % (label, want))
            return policy.EXIT_OK
        ctx.sleep(3)
    ctx.warn("%s: firmware_mode is %r, wanted %r" % (label, seen, want))
    return policy.EXIT_FAILED


def cmd_enter_vibe(cmd, ctx):
    return _transition(ctx, ("iris", "test", "enter-recovery"), "recovery", "enter-vibe")


def cmd_leave_vibe(cmd, ctx):
    return _transition(ctx, ("iris", "restart"), "application", "leave-vibe")


def cmd_check_manifest(cmd, ctx):
    path = Path(os.path.realpath(cmd.manifest))
    if not path.is_file():
        raise Refusal("%s does not exist" % cmd.manifest)
    board = load_board(ctx.local)
    if zipfile.is_zipfile(path):
        manifest, _data, _digest = inspect_bundle(path)
        gate = require_dump_gate(ctx.local, board, ctx.layout, ctx.repo)
        policy.check_bundle_manifest(manifest, ctx.layout, gate.table_sha256)
        ctx.say("bundle manifest accepted")
        return policy.EXIT_OK
    manifest = policy.loads_strict(path.read_text(encoding="utf-8", errors="replace"))
    if isinstance(manifest, dict) and "builds" not in manifest and "components" in manifest:
        gate = require_dump_gate(ctx.local, board, ctx.layout, ctx.repo)
        policy.check_bundle_manifest(manifest, ctx.layout, gate.table_sha256)
        ctx.say("bundle manifest accepted")
        return policy.EXIT_OK
    args_path = path.parent / "flasher_args.json"
    if not args_path.is_file():
        raise Refusal("flasher_args.json is not beside the manifest")
    flasher_args = policy.loads_strict(args_path.read_text(encoding="utf-8", errors="replace"))
    sizes = {}
    for build in manifest.get("builds", []) if isinstance(manifest, dict) else []:
        for part in (build.get("parts") or []) if isinstance(build, dict) else []:
            name = part.get("path") if isinstance(part, dict) else None
            if isinstance(name, str) and ".." not in Path(name).parts and not name.startswith("/"):
                try:
                    sizes[name] = (path.parent / name).stat().st_size
                except OSError:
                    pass
    cache = {}

    def dump_equal(addr, name):
        if "gate" not in cache:
            cache["gate"] = require_dump_gate(ctx.local, board, ctx.layout, ctx.repo)
        part = policy.make_part(addr, (path.parent / name).read_bytes(), name)
        return cache["gate"].sha256_range(addr, part.padded_size) == part.sha256_padded

    policy.check_web_manifest(manifest, flasher_args, sizes, ctx.layout, dump_equal=dump_equal)
    ctx.say("web manifest accepted")
    return policy.EXIT_OK


HANDLERS = {
    "identify": cmd_identify,
    "iris-status": cmd_iris_status,
    "enter-rom": cmd_enter_rom,
    "dump": cmd_dump,
    "gate": cmd_gate,
    "write-flash": cmd_write_flash,
    "verify-flash": cmd_verify_flash,
    "iris-update": cmd_iris_update,
    "enter-vibe": cmd_enter_vibe,
    "leave-vibe": cmd_leave_vibe,
    "check-manifest": cmd_check_manifest,
}


# --------------------------------------------------------------------------- entry point


def usage():
    return ("usage: guard.py {%s} ...\n\n"
            "  identify | iris-status | enter-rom | dump --out DIR | gate\n"
            "  write-flash [--allow-nvs] ADDR FILE [ADDR FILE ...] | verify-flash ADDR FILE ...\n"
            "  iris-update --bundle FILE | enter-vibe | leave-vibe | check-manifest FILE\n\n"
            "exit codes: 0 ok, 1 session failed, 3 refused, 4 identity, 5 dump gate, "
            "6 needs you, 7 lock held\n" % ",".join(policy.SUBCOMMANDS))


def main(argv=None, ctx=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    try:
        cmd = policy.check_argv(argv)
    except Refusal as refusal:
        print("guard: refused: %s" % refusal, file=sys.stderr)
        return refusal.code
    if cmd.help:
        print(usage())
        return policy.EXIT_OK
    ctx = ctx or Context.default()
    try:
        handler = HANDLERS.get(cmd.name)
        if handler is None:
            raise Refusal("%s is not available yet" % cmd.name)
        with board_lock(ctx.local):
            return handler(cmd, ctx)
    except Refusal as refusal:
        ctx.warn("guard: %s: %s" % ("refused" if refusal.code == policy.EXIT_REFUSED else "stopped", refusal))
        return refusal.code


if __name__ == "__main__":
    sys.exit(main())
