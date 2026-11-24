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
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "common"))

import policy  # noqa: E402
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


HANDLERS = {
    "identify": cmd_identify,
    "gate": cmd_gate,
    "write-flash": cmd_write_flash,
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
