"""A bench with no hardware: fake sysfs, fake by-id links, a fake dump and recorders.

Used only by the tests. Nothing here opens a device node or starts a process.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard  # noqa: E402
import policy  # noqa: E402

MAC = "aabbccddeeff"
OTHER_MAC = "112233445566"
ROM_PID = policy.ROM_PID
APP_PID = policy.APP_PID

_TYPES = {"app": 0, "data": 1}
_SUBTYPES = {"test": 0x20, "ota_0": 0x10, "ota": 0x00, "phy": 0x01, "nvs": 0x02,
             "coredump": 0x03, "littlefs": 0x83, "0x41": 0x41}


def encode_table(partitions, md5=True):
    """A partition table image as IDF writes it, built by the test, not by gen_esp32part."""
    body = b""
    for p in partitions:
        body += struct.pack("<2sBBLL16sL", b"\xaa\x50", _TYPES[p.type], _SUBTYPES[p.subtype],
                            p.offset, p.size, p.name.encode().ljust(16, b"\0"), 0)
    if md5:
        body += b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(body).digest()
    return body.ljust(policy.PARTITION_TABLE_SIZE, b"\xff")


class Recorder:
    """Stands in for every external command. Anything it records is a process that would have run."""

    def __init__(self, returncode=0, stdout=""):
        self.calls = []
        self.returncode = returncode
        self.stdout = stdout
        self.by_command = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        out = self.stdout
        for matcher, text in self.by_command:
            if matcher(argv):
                out = text
        return subprocess.CompletedProcess(argv, self.returncode, out, "")


class SessionRecorder:
    def __init__(self, returncode=0):
        self.plans = []
        self.returncode = returncode

    def __call__(self, plan):
        self.plans.append(json.loads(json.dumps(plan)))
        return self.returncode


_DUMP_CACHE = {}


class Bench:
    def __init__(self, mode="rom", mac=MAC, with_dump=True, with_board=True, table=None):
        self.root = Path(tempfile.mkdtemp(prefix="guardtest-"))
        self.local = self.root / "local"
        self.local.mkdir(mode=0o700)
        self.sysfs = self.root / "sys"
        self.byid = self.root / "dev/serial/by-id"
        self.byid.mkdir(parents=True)
        (self.sysfs / "bus/usb/devices").mkdir(parents=True)
        (self.sysfs / "class/tty").mkdir(parents=True)
        self.layout = policy.load_layout()
        self.spawn = Recorder()
        self.session = SessionRecorder()
        self.out, self.err = io.StringIO(), io.StringIO()
        self.mac = mac
        if with_board:
            self.write_board()
        self.devices = 0
        if mode:
            self.add_device(mac, ROM_PID if mode == "rom" else APP_PID)
        self.dump_dir = None
        if with_dump:
            self.make_dump(table=table)

    # ---- construction
    def write_board(self, **overrides):
        data = {"mac": self.mac, "usb_serial": self.mac, "app_pid": APP_PID, "rom_pid": ROM_PID}
        data.update(overrides)
        (self.local / "board.json").write_text(json.dumps(data))

    def add_device(self, serial, pid, vid=policy.VENDOR_ID, link=True):
        self.devices += 1
        bus = "1-%d" % self.devices
        device = self.sysfs / "devices/pci0/usb1" / bus
        interface = device / (bus + ":1.0")
        interface.mkdir(parents=True)
        for name, value in (("idVendor", "%04x" % vid), ("idProduct", "%04x" % pid), ("serial", serial)):
            (device / name).write_text(value + "\n")
        (self.sysfs / "bus/usb/devices" / bus).symlink_to(device)
        (self.sysfs / "bus/usb/devices" / (bus + ":1.0")).symlink_to(interface)
        tty = "ttyACM%d" % (self.devices + 2)
        (self.sysfs / "class/tty" / tty).mkdir()
        (self.sysfs / "class/tty" / tty / "device").symlink_to(interface)
        if link:
            name = "usb-Espressif_Test_%s%s-if00" % (serial, "" if self.devices == 1 else "_%d" % self.devices)
            (self.byid / name).symlink_to(self.root / "dev" / tty)
        return bus

    def make_dump(self, table=None, tamper_b=False, mac=None):
        directory = self.root / "dump"
        directory.mkdir(mode=0o700)
        table = table if table is not None else encode_table(self.layout.partitions)
        key = hashlib.sha256(table).hexdigest()
        for name in ("a.bin", "b.bin"):
            path = directory / name
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT, 0o600)
            os.ftruncate(fd, policy.FLASH_SIZE)
            os.pwrite(fd, table, self.layout.table_offset)
            os.close(fd)
        digest = _DUMP_CACHE.get(key) or _DUMP_CACHE.setdefault(key, guard.sha256_file(directory / "a.bin"))
        if tamper_b:
            fd = os.open(str(directory / "b.bin"), os.O_WRONLY)
            os.pwrite(fd, b"\x00\x01", 0x300000)
            os.close(fd)
        sentinel = {"mac": mac or self.mac, "sha256_a": digest,
                    "sha256_b": guard.sha256_file(directory / "b.bin") if tamper_b else digest,
                    "size": policy.FLASH_SIZE, "partition_table_sha256": policy.table_sha256(table),
                    "dump_dir": str(directory), "created_at": "2026-11-24T00:00:00Z"}
        self.write_sentinel(sentinel)
        self.dump_dir = directory
        return sentinel

    def write_sentinel(self, sentinel):
        (self.local / "dump_gate.json").write_text(json.dumps(sentinel))

    def read_sentinel(self):
        return json.loads((self.local / "dump_gate.json").read_text())

    # ---- use
    def context(self, **overrides):
        values = dict(local=self.local, repo=Path(policy.REPO_ROOT), layout=self.layout,
                      sysfs_root=self.sysfs, byid_dir=self.byid, spawn=self.spawn,
                      session_runner=self.session, sleep=lambda s: None, out=self.out, err=self.err)
        values.update(overrides)
        return guard.Context(**values)

    def run(self, argv, **overrides):
        return guard.main(list(argv), self.context(**overrides))

    def file(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return str(path)

    def nothing_spawned(self):
        return not self.spawn.calls and not self.session.plans

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    @property
    def port(self):
        return str(self.byid / ("usb-Espressif_Test_%s-if00" % self.mac))
