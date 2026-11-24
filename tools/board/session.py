#!/usr/bin/env python3
"""One esptool session for one guard plan. Runs inside the board venv (.local/venv-board).

    session.py PLAN.json

The guard decides, this file executes. It does not trust the plan: before it opens the
port it re-validates every range against partitions_16MB.csv with the real file sizes
and hashes, and for writes it re-checks the dump gate, so a stale or edited plan cannot
write outside the allow range.

Everything that talks to the board happens in a single open session: the vendor README
says that an `esptool read-mac` that opens and closes the port on its own can make an
S31 leave ROM mode, so the MAC re-check, the reads, the writes and the verify share one
connection. It never erases (no erase function is imported), never passes `force`, and
never toggles DTR or RTS itself; entering ROM mode uses esptool's own UnixTightReset.

Output is one JSON line per step. `session.log.json` next to the plan records progress:
`complete` is false from the first write step until the last step has succeeded, so a
write that was interrupted is visible to the next guard run, which then demands a
verify-flash of the same parts first.

Exit codes: 0 done, 1 the device work failed, 2 the plan was refused before the port opened.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import policy  # noqa: E402

OK, FAILED, INVALID = 0, 1, 2
ACTIONS = ("write-flash", "verify-flash", "dump", "enter-rom")
BY_ID = "/dev/serial/by-id/"
RESETS = ("hard-reset", "soft-reset", "no-reset", "no-reset-stub", "watchdog-reset")


class PlanRefused(Exception):
    pass


def load_esptool():
    """esptool's public API, imported only when a real session starts."""
    import esptool.cmds as cmds
    import esptool.reset as reset
    return types.SimpleNamespace(
        connect_esp=cmds.connect_esp, run_stub=cmds.run_stub, attach_flash=cmds.attach_flash,
        read_flash=cmds.read_flash, write_flash=cmds.write_flash, verify_flash=cmds.verify_flash,
        reset_chip=cmds.reset_chip, UnixTightReset=reset.UnixTightReset)


def load_serial():
    import serial
    return serial


# --------------------------------------------------------------------------- log


def read_log(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_log(path, data):
    """Atomic, owner-only. A torn log would read as 'no interrupted write', so replace, never edit."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- validation


def validate_plan(plan, layout, local, by_id=BY_ID):
    """Re-run the policy on the plan. Returns the steps with their file contents loaded."""
    if not isinstance(plan, dict) or plan.get("version") != 1:
        raise PlanRefused("not a version 1 plan")
    action = plan.get("action")
    if action not in ACTIONS:
        raise PlanRefused("unknown action %r" % (action,))
    if plan.get("chip") != policy.CHIP_NAME:
        raise PlanRefused("chip is not %s" % policy.CHIP_NAME)
    if not isinstance(plan.get("mac"), str) or not re.fullmatch(r"[0-9a-f]{12}", plan["mac"]):
        raise PlanRefused("plan has no MAC")
    port = plan.get("port")
    if not isinstance(port, str) or not port.startswith(by_id) or "/" in port[len(by_id):]:
        raise PlanRefused("port must be a /dev/serial/by-id name")
    reset = plan.get("reset", "no-reset")
    if reset not in RESETS:
        raise PlanRefused("unknown reset mode %r" % (reset,))
    steps = plan.get("steps")
    if not isinstance(steps, list):
        raise PlanRefused("plan has no steps")
    allow_nvs = plan.get("allow_nvs") is True
    loaded, writes = [], []
    for number, step in enumerate(steps):
        if not isinstance(step, dict):
            raise PlanRefused("step %d is not an object" % number)
        op = step.get("op")
        if op in ("write", "verify"):
            if action == "dump" or (action == "verify-flash" and op == "write"):
                raise PlanRefused("step %d: %s is not part of %s" % (number, op, action))
            if action == "enter-rom":
                raise PlanRefused("enter-rom has no steps")
            addr, path = step.get("addr"), step.get("file")
            if not isinstance(addr, int) or isinstance(addr, bool) or not isinstance(path, str):
                raise PlanRefused("step %d: needs an integer addr and a file" % number)
            try:
                data = Path(path).read_bytes()
            except OSError as error:
                raise PlanRefused("step %d: cannot read %s: %s" % (number, path, error))
            part = policy.make_part(addr, data, Path(path).name)
            if part.size != step.get("size") or part.sha256 != step.get("sha256"):
                raise PlanRefused("step %d: %s is not the file the guard hashed" % (number, Path(path).name))
            decision = policy.classify(addr, part.size, layout, allow_nvs)
            if decision.tier is policy.Tier.REFUSE:
                raise PlanRefused("step %d: 0x%x refused: %s" % (number, addr, decision.reason))
            if op == "write":
                if decision.tier is policy.Tier.ASK and step.get("tier") != "ask":
                    raise PlanRefused("step %d: 0x%x is an ask-tier write the guard did not flag" % (number, addr))
                writes.append(part)
            loaded.append((step, data))
        elif op == "read":
            if action != "dump":
                raise PlanRefused("step %d: read is only part of dump" % number)
            out = step.get("out")
            if step.get("addr") != 0 or step.get("size") != policy.FLASH_SIZE or not isinstance(out, str):
                raise PlanRefused("step %d: a dump reads the whole flash into a file" % number)
            parent = Path(out).parent
            if not parent.is_dir() or parent.stat().st_mode & 0o077:
                raise PlanRefused("step %d: the dump directory must exist with mode 700" % number)
            loaded.append((step, None))
        else:
            raise PlanRefused("step %d: unknown op %r" % (number, op))
    overlap = policy.check_write_plan(writes, layout, allow_nvs=allow_nvs).refusals if writes else ()
    if overlap:
        raise PlanRefused("; ".join(overlap))
    if action == "write-flash":
        if not writes:
            raise PlanRefused("write-flash has no write step")
        ids = {(s["addr"], s["sha256"]) for s, _ in loaded if s["op"] == "write"}
        verified = {(s["addr"], s["sha256"]) for s, _ in loaded if s["op"] == "verify"}
        if ids - verified:
            raise PlanRefused("every write must be followed by its verify")
    if action in ("verify-flash", "write-flash", "dump") and not loaded:
        raise PlanRefused("plan has nothing to do")
    return loaded, bool(writes)


def default_gate_check(local, mac):
    import guard
    board = guard.Board(mac, "", 0, 0, "")
    guard.require_dump_gate(local, board, policy.load_layout())


# --------------------------------------------------------------------------- run


def emit(stream, record):
    print(json.dumps(record, sort_keys=True), file=stream, flush=True)


def run_plan(plan, *, log_path, api=None, serial_api=None, layout=None, gate_check=None,
             stdout=None, now=stamp, by_id=BY_ID):
    """Execute one plan. Returns 0, 1 or 2. `api` and `serial_api` are injected by the tests."""
    out = stdout or sys.stdout
    layout = layout or policy.load_layout()
    local = Path(log_path).parent
    try:
        loaded, has_writes = validate_plan(plan, layout, local, by_id)
        prior = read_log(log_path)
        interrupted = policy.interrupted_write(prior)
        if has_writes and interrupted is not None:
            raise PlanRefused("an earlier write did not finish; verify it first")
        if has_writes:
            (gate_check or default_gate_check)(local, plan["mac"])
    except PlanRefused as error:
        emit(out, {"ok": False, "refused": str(error)})
        return INVALID
    except Exception as error:  # the dump gate refusing is a Refusal; either way nothing was opened
        emit(out, {"ok": False, "refused": "%s: %s" % (type(error).__name__, error)})
        return INVALID

    action = plan["action"]
    if action == "enter-rom":
        return _enter_rom(plan, api, serial_api, out, log_path, now)

    api = api or load_esptool()
    try:
        with api.connect_esp(port=plan["port"], chip="esp32s31", before="no-reset") as esp:
            if getattr(esp, "CHIP_NAME", None) != policy.CHIP_NAME:
                raise RuntimeError("chip is %r, not %s" % (getattr(esp, "CHIP_NAME", None), policy.CHIP_NAME))
            mac = "".join("%02x" % byte for byte in esp.read_mac())
            if mac != plan["mac"]:
                raise RuntimeError("the chip in this session is not the board the guard identified")
            emit(out, {"ok": True, "step": "identity"})
            esp = api.run_stub(esp)
            api.attach_flash(esp)
            if has_writes:
                write_log(log_path, {"complete": False, "plan": plan, "started_at": now(), "done": []})
            done = []
            for number, (step, data) in enumerate(loaded):
                op = step["op"]
                if op == "write":
                    api.write_flash(esp, [(step["addr"], data)])
                elif op == "verify":
                    api.verify_flash(esp, [(step["addr"], data)])
                else:
                    _read(api, esp, step)
                done.append({"step": number, "op": op, "addr": step["addr"]})
                if has_writes:
                    write_log(log_path, {"complete": False, "plan": plan, "started_at": now(), "done": done})
                emit(out, {"ok": True, "step": number, "op": op, "addr": step["addr"]})
            if plan.get("reset", "no-reset") != "no-reset":
                api.reset_chip(esp, plan["reset"])
    except BaseException as error:  # esptool raises FatalError and sometimes SystemExit
        emit(out, {"ok": False, "error": "%s: %s" % (type(error).__name__, error)})
        return FAILED
    if has_writes:
        write_log(log_path, {"complete": True, "plan": plan, "finished_at": now()})
    elif interrupted is not None and policy.verify_clears(prior, plan):
        write_log(log_path, {"complete": True, "plan": prior.get("plan"), "cleared_by": plan,
                             "finished_at": now()})
    emit(out, {"ok": True, "done": True})
    return OK


def _read(api, esp, step):
    out = step["out"]
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # owner-only before any byte arrives
    os.close(fd)
    api.read_flash(esp, step["addr"], step["size"], out)


def _enter_rom(plan, api, serial_api, out, log_path, now):
    """esptool's own reset into the ROM loader against the app's -if00 port. Nothing is read."""
    try:
        api = api or load_esptool()
        serial_api = serial_api or load_serial()
        port = serial_api.serial_for_url(plan["port"], do_not_open=True)
        try:
            api.UnixTightReset(port)()
        finally:
            port.close()
    except BaseException as error:
        emit(out, {"ok": False, "error": "%s: %s" % (type(error).__name__, error)})
        return FAILED
    emit(out, {"ok": True, "done": True, "action": "enter-rom"})
    return OK


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: session.py PLAN.json", file=sys.stderr)
        return INVALID
    plan_path = Path(argv[0]).resolve()
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "refused": "unreadable plan: %s" % error}))
        return INVALID
    return run_plan(plan, log_path=plan_path.parent / "session.log.json")


if __name__ == "__main__":
    sys.exit(main())
